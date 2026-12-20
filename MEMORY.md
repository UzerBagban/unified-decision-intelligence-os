# MEMORY.md — Project Knowledge & Persistent Context

Living reference of verified repository state, domain concepts, and architectural boundaries for **Unified Decision Intelligence OS**. Update this file whenever new modules, schemas, or tooling are added.

---

## 1. Repository State (Phases 1–6 Complete)

- **Current contents:** Documentation and architecture diagrams (`README.md`, `docs/PRD.md`, `docs/architecture.md`, `docs/diagrams/*.excalidraw`), engineering governance (`AGENTS.md`, `MEMORY.md`, `DECISIONS.md`, `WORKFLOWS.md`, `references/`), local infra (`docker-compose.yml`, `.env.example`), full backend (`backend/app/core/`, `backend/app/models/oltp.py`, `backend/alembic/versions/0001_initial_oltp_schema.py`, `backend/alembic/versions/0002_audit_log_immutability_trigger.py`, `backend/app/repositories/olap.py`, `backend/app/repositories/clickhouse.py`, `backend/app/engines/`, `backend/app/schemas/api.py`, `backend/app/routers/`, `backend/app/main.py`, `backend/workers/`, `backend/tests/`), and full 6-route frontend SPA (`frontend/src/api/`, `frontend/src/context/`, `frontend/src/components/`, `frontend/src/pages/`, `frontend/src/__tests__/`).
- **Implementation status:** **Phases 1 through 6 implemented, hardened, and merged to `main`**:
  - **Backend (`uv`):** `uv run pytest -v` (100 passed), `uv run ruff check .` (0 errors), `uv run ruff format --check .` (44 files formatted), `uv run mypy app workers` (0 issues in 31 source files), and `uv run bandit -r app workers -ll` (0 medium/high issues across 8,378 LOC).
  - **Frontend (`pnpm`):** Route pages are lazy-loaded with a shared loading status. `pnpm test --run` (3 test files, 27 passed), `pnpm lint`, `pnpm typecheck`, and `pnpm build` all pass; production build has no chunk-size warning (largest chunk: 443.70 kB; initial chunk: 294.19 kB).
  - **CI & Stage 5 Live Smoke Verification:** GitHub Actions CI run `50665226914` passed on `d934b9e` (`Backend Checks` 52s, `Frontend Checks` 27s). Stage 5 live smoke test passed against Docker Compose PostgreSQL 16 + Redis 7 (bound to `5433`/`6380` locally to avoid host `5432`/`6379` conflicts): Alembic `0001`+`0002` applied (after widening PostgreSQL `alembic_version.version_num` from `VARCHAR(32)` to `VARCHAR(128)` for the 35-char `0002_audit_log_immutability_trigger` ID), `workers.seed_and_train` succeeded (4 users, 3 rules, 2 connectors, 1,620 KPI facts, 24 accounts, 8 SKU records, `v1.0.0` model), `/health` + `/ready` + auth/RBAC (`401`/`403`) + `POST /api/kpis/investigations` -> `GET /api/audit` + Redis SHAP cache key (`churn:shap:...`) + PostgreSQL `trg_audit_log_immutable` blocking `UPDATE`/`DELETE` + all 6 SPA routes (`vite preview` HTTP 200) all verified.
- **Known deferred / follow-up items:** None — ClickHouse `ClickHouseOLAPRepository` (`OLAP_ENGINE=clickhouse`), Admin pricing rule & RBAC `/api/users` CRUD (+ UI), small-sample (`<= 6`) MAD scaling & `warmup_days=14` KPI warmup, bounded worker `idempotency_key`, `StringConstraints(strip_whitespace=True)`, `create_app(settings=...)` state propagation, and `KpiExplorerPage` fallback polish are all implemented and tested.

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
- **API & Auth Gateway:** FastAPI with JWT/session auth + RBAC middleware, Redis cache (expensive aggregations, SHAP/Pareto payloads), and domain routers (`/api/auth`, `/api/users`, `/api/overview`, `/api/kpis`, `/api/churn`, `/api/pricing`, `/api/audit`, `/api/connectors`).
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
