# MEMORY.md — Project Knowledge & Persistent Context

Living reference of verified repository state, domain concepts, and architectural boundaries for **Unified Decision Intelligence OS**. Update this file whenever new modules, schemas, or tooling are added.

---

## 1. Repository State (Phases 1–5 Complete)

- **Current contents:** Documentation and architecture diagrams (`README.md`, `docs/PRD.md`, `docs/architecture.md`, `docs/diagrams/*.excalidraw`), engineering governance (`AGENTS.md`, `MEMORY.md`, `DECISIONS.md`, `WORKFLOWS.md`, `references/`), local infra (`docker-compose.yml`, `.env.example`), full backend (`backend/app/core/`, `backend/app/models/oltp.py`, `backend/alembic/versions/0001_initial_oltp_schema.py`, `backend/alembic/versions/0002_audit_log_immutability_trigger.py`, `backend/app/repositories/olap.py`, `backend/app/engines/`, `backend/app/schemas/api.py`, `backend/app/routers/`, `backend/app/main.py`, `backend/workers/`, `backend/tests/`), and full 6-route frontend SPA (`frontend/src/api/`, `frontend/src/context/`, `frontend/src/components/`, `frontend/src/pages/`, `frontend/src/__tests__/`).
- **Implementation status:** **Phases 1 through 5 implemented, hardened via 4-round adversarial `/review-loop`, and merged to `main` (PR #1, commit `3604154`)**:
  - **Backend (`uv`):** `uv run pytest -v` (92 passed across 8 test files), `uv run ruff check .` (0 errors), `uv run ruff format --check .` (41 files formatted), `uv run mypy app workers` (0 issues in 29 source files), and `uv run bandit -r app workers -ll` (0 medium/high issues across 7,006 LOC).
  - **Frontend (`pnpm`):** `pnpm test --run` (3 test files, 22 passed), `pnpm lint` (0 errors/warnings), `pnpm tsc --noEmit` (0 errors), and `pnpm build` (production bundle built cleanly).
- **Known deferred / follow-up items:**
  - ClickHouse `OLAPRepository` adapter (`OLAP_ENGINE=clickhouse` fails fast with `NotImplementedError`; DuckDB is active).
  - Dedicated pricing rule CRUD & RBAC user-management endpoints.
  - Small-sample (`<= 6` points) KPI MAD scale estimator & prior warmup lookback window; worker `idempotency_key` bounding in `backend/workers/main.py`; `strip_whitespace` constraints on request schemas; `create_app(settings=...)` propagation to `app.state.settings`; and `KpiExplorerPage` `setDrilldownData`/`activeSeries` fallback polish on subsequent failed refetches.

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
