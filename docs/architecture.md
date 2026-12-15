# System Architecture: Unified Decision Intelligence OS

## 1. Overview
The platform uses a modular-monolith / service-oriented architecture with a **multi-page React + TypeScript frontend**, a **FastAPI backend**, **background workers** for ML scoring and anomaly detection, and a **shared relational + analytical storage layer**.

See diagrams:
- [architecture.excalidraw](./diagrams/architecture.excalidraw) — Component & data flow architecture
- [workflow.excalidraw](./diagrams/workflow.excalidraw) — Cross-module event & decision workflow

## 2. Layers

### Frontend (Multi-Page SPA)
- **Router:** React Router with 6 top-level routes (`/`, `/kpis`, `/churn`, `/pricing`, `/audit`, `/settings`).
- **Shared State:** Global date range, tenant/workspace context, and deep-linked entity IDs (`?account_id=...`, `?anomaly_id=...`).

### API & Auth Gateway (FastAPI)
- JWT / session auth + RBAC middleware.
- Domain routers: `/api/overview`, `/api/kpis`, `/api/churn`, `/api/pricing`, `/api/audit`, `/api/connectors`.
- Redis cache for expensive aggregations and SHAP/Pareto payloads.

### Domain Engines & Workers
1. **KPI Anomaly Engine:** Scheduled Holt-Winters / Z-score detector + parallel dimensional SQL drill-down.
2. **Churn Decision Engine:** XGBoost / LogReg scoring + TreeSHAP explainer + counterfactual recourse optimizer.
3. **Pricing Guardrail Engine:** Cost-floor evaluator, floor-breach ML predictor, and override approval state machine.
4. **Cross-Module Event Bus:** Emits domain events (`anomaly.detected`, `guardrail.breached`, `churn.risk_spiked`) so modules trigger downstream workflows automatically.

### Storage Layer
- **PostgreSQL:** Operational state (users, rules, interventions, approval queue, append-only `audit_log`).
- **ClickHouse / DuckDB:** Time-series metrics, usage events, and fast dimensional OLAP queries.
- **Model Registry / Artifacts:** Versioned `.joblib` models and evaluation metadata.
