# PRD: Unified Decision Intelligence OS

## 1. Problem Statement
Business, data, and operations teams frequently end up with disconnected, single-page point tools: one dashboard for KPI anomalies, another for customer churn, and another for pricing/margin guardrails. Because these tools do not share state or workflows, teams cannot trace how a pricing change causes a margin anomaly or drives account churn.

## 2. Target Users
- **Head of Ops / VP Finance:** Monitors overall business health, approves high-impact pricing overrides, and reviews audit trails.
- **Data / Business Analyst:** Investigates KPI anomalies, slices dimensions, and validates model attributions.
- **Customer Success Manager (CSM):** Works the prioritized churn save queue using counterfactual recommendations.

## 3. Multi-Page Functional Requirements

### Page 1: Executive Overview (`/`)
- Unified KPI strip: Net Revenue Retention, Gross Margin %, Active Critical Anomalies, Expected Save Value at Risk.
- Cross-module incident feed linking anomalies, churn spikes, and pricing breaches.

### Page 2: KPI Explorer & Drill-Down (`/kpis`)
- Seasonal baseline modeling (Holt-Winters) with configurable `|Z|` thresholds.
- Multi-dimensional drill-down (region, channel, segment, plan tier) and Pareto contributor ranking.
- "Create Investigation" action that links an anomaly to affected accounts or SKUs.

### Page 3: Churn & CS Action Queue (`/churn`)
- Account risk table ranked by Expected Save Value (ARR × Churn Probability × Saveability).
- Account detail drawer with TreeSHAP feature attributions and locked-firmographic counterfactual recourse.
- One-click CS playbook assignment and outcome tracking.

### Page 4: Pricing & Margin Guardrails (`/pricing`)
- Multi-channel cost-floor calculator and margin defense rules.
- Breach predictor & simulation ("what-if" discount impact on margin and churn).
- Approval queue for price overrides with immutable audit logging.

### Page 5: Alerts & Audit Log (`/audit`)
- Unified timeline of automated detections, cross-module triggers, and user approvals.
- Filterable by module, severity, actor, and date range.

### Page 6: Connectors & Settings (`/settings`)
- Manage data connectors (Postgres, ClickHouse, REST/CSV), refresh schedules, and RBAC permissions.

## 4. Non-Functional Requirements
- **Multi-tenancy & RBAC:** Viewer, Analyst, CSM, Admin roles.
- **Auditability:** Append-only event log for all pricing overrides and CS interventions.
- **Async Execution:** Heavy model scoring, anomaly scans, and drill-downs run via background workers.

## 5. Success Metrics
- Time from anomaly detection to root-cause + action reduced by >60%.
- 100% of pricing overrides and churn interventions linked to a traceable audit record.
