import { NavLink, Route, Routes } from 'react-router-dom';

interface RouteSectionProps {
  title: string;
  description: string;
}

const NAV_ITEMS = [
  { to: '/', label: 'Executive Overview', end: true },
  { to: '/kpis', label: 'KPI Explorer', end: false },
  { to: '/churn', label: 'Churn Queue', end: false },
  { to: '/pricing', label: 'Pricing Guardrails', end: false },
  { to: '/audit', label: 'Alerts & Audit', end: false },
  { to: '/settings', label: 'Settings', end: false },
] as const;

function RouteSection({ title, description }: RouteSectionProps) {
  return (
    <section aria-labelledby="page-heading">
      <h1 id="page-heading">{title}</h1>
      <p>{description}</p>
    </section>
  );
}

export function App() {
  return (
    <div>
      <header>
        <div>Unified Decision Intelligence OS</div>
        <nav aria-label="Primary navigation">
          <ul>
            {NAV_ITEMS.map((item) => (
              <li key={item.to}>
                <NavLink to={item.to} end={item.end}>
                  {item.label}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
      </header>
      <main>
        <Routes>
          <Route
            path="/"
            element={
              <RouteSection
                title="Executive Overview"
                description="Cross-domain KPI health, critical anomalies, and save value at risk."
              />
            }
          />
          <Route
            path="/kpis"
            element={
              <RouteSection
                title="KPI Explorer & Drill-Down"
                description="Seasonal baselines, anomaly corridors, and dimensional Pareto drill-down."
              />
            }
          />
          <Route
            path="/churn"
            element={
              <RouteSection
                title="Churn & CS Action Queue"
                description="Prioritized account risk queue with SHAP drivers and counterfactual recourse."
              />
            }
          />
          <Route
            path="/pricing"
            element={
              <RouteSection
                title="Pricing & Margin Guardrails"
                description="Cost-floor calculator, margin defense rules, and override approval queue."
              />
            }
          />
          <Route
            path="/audit"
            element={
              <RouteSection
                title="Alerts & Audit Log"
                description="Unified timeline of detections, cross-module triggers, and approvals."
              />
            }
          />
          <Route
            path="/settings"
            element={
              <RouteSection
                title="Connectors & Settings"
                description="Data source connectors, refresh schedules, thresholds, and RBAC roles."
              />
            }
          />
        </Routes>
      </main>
    </div>
  );
}

export default App;
