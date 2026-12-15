# MEMORY.md — Project Knowledge & Persistent Context

Living reference of verified repository state, domain concepts, and architectural boundaries for **Unified Decision Intelligence OS**. Update this file whenever new modules, schemas, or tooling are added.

---

## 1. Repository State (Phase 1 Complete)

- **Current contents:** Documentation and architecture diagrams (`README.md`, `docs/PRD.md`, `docs/architecture.md`, `docs/diagrams/architecture.excalidraw`, `docs/diagrams/workflow.excalidraw`, `.vscode/settings.json`), engineering governance (`AGENTS.md`, `MEMORY.md`, `DECISIONS.md`, `WORKFLOWS.md`, `references/`), local infra (`docker-compose.yml`, `.env.example`, `.gitignore`), backend package & test scaffold (`backend/pyproject.toml`, `backend/uv.lock`, `backend/app/`, `backend/workers/`, `backend/tests/`, `backend/.gitignore`), and frontend SPA scaffold (`frontend/package.json`, `frontend/pnpm-lock.yaml`, `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/eslint.config.js`, `frontend/src/`, `frontend/.gitignore`).
- **Implementation status:** **Phase 1 complete and verified on `main`** (`UzerBagban/phase1-infra`, `UzerBagban/phase1-backend`, and `UzerBagban/phase1-frontend` merged; `.gitignore` rules deduplicated across root, `backend/`, and `frontend/`). Domain routers, ML/OLAP engines, DB migrations, and routed UI pages remain to be built in Phase 2+.
- **Verified tooling & environment:**
  - **Infra:** Docker Compose (`postgres:16-alpine`, `redis:7-alpine`) validated via `docker compose --env-file .env.example config`.
  - **Backend (`uv`):** `backend/uv.lock` synced cleanly (76 packages installed into `backend/.venv` with CPython 3.14.7; `requires-python >= 3.11`); `pytest` (1 smoke test, 100% branch coverage), `ruff check`, `ruff format --check`, strict `mypy app workers`, and `bandit -r app workers` all pass inside `uv run`.
  - **Frontend (`pnpm` v11.25.0):** `frontend/pnpm-lock.yaml` installed cleanly (274 packages: React 19.3.1, React Router DOM 7.18.7, Recharts 3.11.3, Lucide React 1.91.0, TypeScript 5.9.3 with `strict: true`, Vite 8.4.3, Vitest 5.1.2, ESLint 10.17.0); `pnpm test` (2 tests), `pnpm lint`, `pnpm tsc --noEmit`, and `pnpm build` all pass.

---

## 2. Product Scope & Six Routed Pages

Defined in [README.md](./README.md) and [docs/PRD.md](./docs/PRD.md):

| Route | Page | Core Capabilities |
| :--- | :--- | :--- |
| `/` | **Executive Overview** | Cross-domain KPI strip (Net Revenue Retention, Gross Margin %, Active Critical Anomalies, Expected Save Value at Risk) + cross-module incident feed. |
| `/kpis` | **KPI Explorer & Drill-Down** | Holt-Winters seasonal baselines, configurable `\|Z\| > 2.5` anomaly corridors, dimensional SQL/Pareto drill-down (`region`, `channel`, `segment`, `plan_tier`), "Create Investigation" linking anomalies to accounts/SKUs. |
| `/churn` | **Churn & CS Action Queue** | Accounts ranked by Expected Save Value (`ARR × Churn Probability × Saveability`), detail drawer with TreeSHAP drivers + locked-firmographic counterfactual recourse, one-click CS playbook assignment & outcome tracking. |
| `/pricing` | **Pricing & Margin Guardrails** | Multi-channel cost-floor calculator, margin defense rules, floor-breach ML predictor & "what-if" discount simulation, override approval queue with immutable audit logging. |
| `/audit` | **Alerts & Audit Log** | Append-only unified timeline of automated detections, cross-module triggers, rule triggers, and human approvals; filterable by module, severity, actor, and date range. |
| `/settings` | **Connectors & Settings** | Data connectors (Postgres, ClickHouse, REST/CSV), refresh schedules, detection thresholds, and RBAC roles (`Viewer`, `Analyst`, `CSM`, `Admin`). |

---

## 3. Target System Architecture

Defined in [docs/architecture.md](./docs/architecture.md) and [docs/diagrams/architecture.excalidraw](./docs/diagrams/architecture.excalidraw):

- **Frontend:** Multi-page React + TypeScript SPA using React Router with shared global state (date range, tenant/workspace context) and URL deep links (`?account_id=...`, `?anomaly_id=...`).
- **API & Auth Gateway:** FastAPI with JWT/session auth + RBAC middleware, Redis cache (expensive aggregations, SHAP/Pareto payloads), and 6 domain routers:
  - `/api/overview`
  - `/api/kpis`
  - `/api/churn`
  - `/api/pricing`
  - `/api/audit`
  - `/api/connectors`
- **Domain Engines & Background Workers:**
  1. **KPI Anomaly Engine:** Scheduled Holt-Winters / Z-score detector + parallel dimensional SQL drill-down.
  2. **Churn Decision Engine:** XGBoost / LogReg scoring + TreeSHAP explainer + counterfactual recourse optimizer.
  3. **Pricing Guardrail Engine:** Cost-floor evaluator, floor-breach ML predictor, and override approval state machine.
  4. **Cross-Module Event Bus:** Domain events (`anomaly.detected`, `guardrail.breached`, `churn.risk_spiked`) driving automated downstream workflows.
- **Storage Layer:**
  - **PostgreSQL (OLTP):** Users, rules, interventions, approval queue, append-only `audit_log`.
  - **ClickHouse / DuckDB (OLAP):** Time-series metrics, usage events, snapshots, dimensional OLAP queries.
  - **Model Registry / Artifacts:** Versioned `.joblib` models and evaluation metadata.

---

## 4. End-to-End Cross-Module Workflow

Defined in [docs/diagrams/workflow.excalidraw](./docs/diagrams/workflow.excalidraw):

1. **Pricing Guardrail** detects a floor breach (`guardrail.breached`).
2. Triggers **KPI Anomaly Engine** margin-drop drill-down (`anomaly.detected`).
3. Correlates with **Churn Decision Engine** (TreeSHAP + counterfactual recourse, `churn.risk_spiked`).
4. Evaluates **Approval Required?** gate; routes to **CS / Ops Action Queue** for human review & playbook execution.
5. Writes immutable outcome record to **Audit Log**.

---

## 5. Target Success Metrics & Constraints

- **Target metrics:** >60% reduction in time from anomaly detection to root-cause + action; 100% of pricing overrides and churn interventions linked to a traceable audit record.
- **Non-functional invariants:** Multi-tenancy with 4 RBAC roles (`Viewer`, `Analyst`, `CSM`, `Admin`); append-only `audit_log`; async worker execution for heavy scoring/scans/drill-downs.
