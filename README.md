# Unified Decision Intelligence OS

An end-to-end, multi-page **Decision Intelligence Operating System** for SaaS and e-commerce operations. It unifies **KPI Anomaly Detection**, **Churn Risk & Counterfactual Retention**, and **Pricing / Margin Guardrails** into a single connected platform—surpassing isolated, single-page point solutions.

## Why This Surpasses Earlier Projects

| Dimension | Earlier Point Tools | Unified Decision Intelligence OS |
| :--- | :--- | :--- |
| **UI Scope** | Single-page dashboards (`App.tsx` / `dashboard.html`) | 6 routed pages with shared navigation, global filters, and drill-down state |
| **Workflow** | Isolated read/analyze views | Cross-module triggers (e.g., pricing breach → margin drop → KPI anomaly → churn risk queue) |
| **Data Layer** | Separate SQLite / DuckDB / bespoke schemas | Shared analytical + operational store with unified Account, SKU, and KPI entities |
| **Governance** | Minimal or static config | Role-based access, approval queues, and immutable audit log |

## Pages

1. **Executive Overview** (`/`) — Cross-domain health score, revenue at risk, active anomalies, and guardrail breaches.
2. **KPI Explorer & Drill-Down** (`/kpis`) — Time-series baselines, `|Z| > 2.5` anomaly corridors, and dimensional SQL/Pareto root-cause drill-down.
3. **Churn & CS Action Queue** (`/churn`) — Account churn scores, TreeSHAP drivers, counterfactual recourse, and Expected Save Value prioritization.
4. **Pricing & Margin Guardrails** (`/pricing`) — Channel price floors, margin simulations, automated suppression/adjustment rules, and approval queue.
5. **Alerts & Audit Log** (`/audit`) — Cross-module event timeline, rule triggers, and human-in-the-loop decision history.
6. **Connectors & Settings** (`/settings`) — Data source connectors, schedules, thresholds, and RBAC roles.

## Documentation & Diagrams

- [Product Requirements (PRD)](./docs/PRD.md)
- [System Architecture & Data Model](./docs/architecture.md)
- [Architecture Diagram (Excalidraw)](./docs/diagrams/architecture.excalidraw)
- [Cross-Module Workflow Diagram (Excalidraw)](./docs/diagrams/workflow.excalidraw)

## Project Status & Verification

- **Status:** Phases 1–6 implemented, hardened via adversarial review loop, and merged to `main`. GitHub Actions CI (`50665226914` on `d934b9e`) and Stage 5 live Docker Compose smoke test (PostgreSQL 16 + Redis 7, Alembic `0001`+`0002`, `workers.seed_and_train`, `/health`/`/ready`, auth/RBAC, `audit_log` immutability trigger, Redis cache, and all 6 SPA routes) passed. No phase 7 scope is currently documented.
- **Backend (`backend/`):** FastAPI + SQLAlchemy 2.0/Alembic + DuckDB/ClickHouse OLAP + KPI/Churn/Pricing engines + Cross-Module Event Bus & workers + `/api/users` RBAC (`uv run pytest -v`, `ruff`, `mypy`, and `bandit -ll` clean).
- **Frontend (`frontend/`):** React 19 + TypeScript 5.9 + React Router 7 + Recharts 3 6-route SPA with lazy-loaded route pages (`pnpm test --run`, `eslint`, `tsc --noEmit`, and `vite build` clean; largest production chunk 443.70 kB).

## Quick Start

```powershell
# 1. Start PostgreSQL & Redis
docker compose up -d

# 2. Backend migrations, API & tests
cd backend
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
uv run pytest -v

# 3. Frontend SPA & tests
cd ../frontend
pnpm dev
pnpm test --run
```
