# DECISIONS.md — Technical Decisions & Iteration Logs

Architectural Decision Records (ADRs) and iteration log for **Unified Decision Intelligence OS**. Add a new entry whenever a significant architectural, data-model, ML, security, or tooling choice is made or revised.

---

## Decision Register

### ADR-001: Modular-Monolith / Service-Oriented Split with Multi-Page SPA
- **Date:** 2026-12-16
- **Status:** Accepted (Baseline from `docs/architecture.md`)
- **Context:** Earlier point tools split KPI anomalies, churn risk, and pricing guardrails into disconnected single-page apps, preventing cross-module root-cause tracing.
- **Decision:** Build a unified 6-route React + TypeScript SPA (`/`, `/kpis`, `/churn`, `/pricing`, `/audit`, `/settings`) backed by a FastAPI API/Auth gateway, domain engines (`kpi_anomaly`, `churn_decision`, `pricing_guardrail`), background workers, and a cross-module event bus.
- **Consequences:** Shared entities (`Account`, `SKU`, `KPI`), URL deep links (`?account_id=...`, `?anomaly_id=...`), and coordinated workflows without premature microservice sprawl.

### ADR-002: Dual OLTP (PostgreSQL) + OLAP (ClickHouse / DuckDB) Storage Layer
- **Date:** 2026-12-16
- **Status:** Accepted (OLAP engine selection for local vs. prod open)
- **Context:** Operational workflows (RBAC, pricing override approvals, immutable `audit_log`) require ACID transactions, while KPI baselines and dimensional Pareto drill-downs scan large time-series/event datasets.
- **Decision:** Use PostgreSQL for transactional OLTP state (`users`, `rules`, `interventions`, `approval_queue`, append-only `audit_log`) and ClickHouse or DuckDB for OLAP time-series, usage events, and snapshots, fronted by repository interfaces and Redis caching for expensive SHAP/Pareto payloads.
- **Consequences:** Requires clear data-ownership boundaries and a Liskov-substitutable OLAP repository abstraction so DuckDB (local/dev) and ClickHouse (production scale) remain interchangeable.

### ADR-003: Cross-Module Event Bus & Human-in-the-Loop Approval Gate
- **Date:** 2026-12-16
- **Status:** Accepted (Baseline from `docs/PRD.md` & `docs/diagrams/workflow.excalidraw`)
- **Context:** Pricing floor breaches impact gross margin and downstream account churn; overrides and CS interventions require governance.
- **Decision:** Emit typed domain events (`guardrail.breached`, `anomaly.detected`, `churn.risk_spiked`) through an internal event bus / worker queue, routing high-impact overrides through an explicit approval state machine and recording 100% of decisions in an append-only `audit_log`.
- **Consequences:** Event handlers must be idempotent and carry correlation IDs across modules.

### ADR-004: Interpretable Churn Scoring with Locked-Firmographic Counterfactuals
- **Date:** 2026-12-16
- **Status:** Accepted (Baseline from `docs/PRD.md` & `docs/architecture.md`)
- **Context:** CSMs need prioritized, actionable save recommendations rather than opaque risk scores.
- **Decision:** Score churn via XGBoost / LogReg models stored as versioned `.joblib` artifacts, compute TreeSHAP driver attributions, rank accounts by Expected Save Value (`ARR × Churn Probability × Saveability`), and constrain counterfactual recourse so firmographic attributes remain immutable.
- **Consequences:** Model artifacts must be version-pinned with evaluation metadata, and heavy SHAP/recourse computations must run asynchronously or be cached in Redis.

### ADR-005: Engineering Governance Scaffold & 5-Role Delivery Pipeline
- **Date:** 2026-12-16
- **Status:** Accepted
- **Context:** Initializing repository governance before application code is written.
- **Decision:** Establish `AGENTS.md`, `MEMORY.md`, `DECISIONS.md`, `WORKFLOWS.md`, and `references/` in the repo root enforcing the 5-role pipeline (`Design -> Architecture -> Development -> QA -> Deployment`), SOLID/OWASP/WCAG 2.1 AA gates, and scoped Skills/MCP audit rules.
- **Consequences:** All upcoming backend, frontend, ML, and infra scaffolds must conform to these contracts and pass the defined automated gates.

### ADR-006: Phase 1 Monorepo Tooling, Lockfiles & Local Infra Baseline
- **Date:** 2026-12-16
- **Status:** Accepted
- **Context:** Establishing reproducible local infrastructure, Python backend, and TypeScript frontend toolchains aligned with `AGENTS.md` quality gates before Phase 2 domain implementation.
- **Decision:** Standardize on Docker Compose (`postgres:16-alpine` + `redis:7-alpine` configured via `.env.example`), `uv` + `hatchling` for `backend/` (`backend/uv.lock`, `requires-python >= 3.11`, FastAPI/SQLAlchemy/DuckDB/XGBoost/SHAP/statsmodels, `pytest`/`pytest-cov`, `ruff`, strict `mypy`, `bandit`), and `pnpm` for `frontend/` (`frontend/pnpm-lock.yaml`, React 19, React Router 7, Recharts 3, TypeScript 5.9 strict mode, Vite 8, Vitest 5, ESLint 10). Keep shared environment/Python/coverage ignores in root `.gitignore` and scope `backend/.gitignore` and `frontend/.gitignore` to package-specific artifacts.
- **Consequences:** Reproducible environments via committed lockfiles (`uv.lock`, `pnpm-lock.yaml`) and verified Phase 1 CI-equivalent gates on `main` without global `ruff`/`mypy` dependencies.

### ADR-007: Adversarial Review-Loop Hardening & Production Safety Invariants
- **Date:** 2026-12-19
- **Status:** Accepted
- **Context:** Multi-round adversarial review of Phases 2–5 exposed contract mismatches, event-loop blocking, concurrency races, cross-tenant edge cases, and key-length risks prior to merging PR #1.
- **Decision:** Enforce server-side floor/margin recomputation on pricing overrides, atomic conditional `UPDATE ... WHERE status = 'pending'` transitions, SHA-256 bounded (`<= 128` char) cascading `AuditLog.idempotency_key` values, `asyncio.to_thread` offloading for sync DuckDB/Holt-Winters/Argon2 work, database-level append-only triggers (`0002_audit_log_immutability_trigger.py`), `AVG` aggregation for ratio KPIs, gated dev-only demo credentials, and tenant/user-keyed React `<Routes>` remounting.
- **Consequences:** Verified across 4 clean-worktree review rounds (92 backend tests, 22 frontend tests) and squash-merged to `main` in commit `3604154`.

### ADR-008: ClickHouse HTTP Adapter, Admin Rule/User CRUD & KPI/Worker Hardening
- **Date:** 2026-12-19
- **Status:** Accepted
- **Context:** Phase 6 resolved all deferred items from PR #1: `OLAP_ENGINE=clickhouse` support, Admin pricing guardrail CRUD and RBAC `/api/users` management with full UI workflows, small-sample (`<= 6`) KPI MAD scaling with prior warmup history, bounded worker `idempotency_key` values, request whitespace sanitization, `create_app(settings=...)` runtime propagation, and `KpiExplorerPage` state fallback stability.
- **Decision:** Implement `ClickHouseOLAPRepository` using `httpx` with bound `param_*` query parameters, `ReplacingMergeTree` + `FINAL` read semantics, `avgOrNull` ratio handling, and injectable `httpx.BaseTransport` for offline unit testing; enforce sole-active-Admin protection (`422`) and append-only `AuditLog` entries on all pricing rule and `/api/users` mutations; share `bounded_idempotency_key` across the event bus and workers; and propagate `app.state.settings` via `get_active_settings` while honoring test `dependency_overrides`.
- **Consequences:** DuckDB and ClickHouse adapters remain cleanly Liskov-substitutable (`OLAPRepository`) across both the API gateway and background workers, and Admin governance workflows carry full client/server parity and immutable audit trails.

---

## ADR Template

```markdown
### ADR-NNN: <Short Title>
- **Date:** YYYY-MM-DD
- **Status:** Proposed | Accepted | Superseded by ADR-XXX
- **Context:** What problem or constraint motivates this decision?
- **Decision:** What is being chosen?
- **Consequences:** Trade-offs, migration needs, and verification requirements.
```

---

## Iteration Log

| Date | Iteration | Summary | Linked Docs / ADRs |
| :--- | :--- | :--- | :--- |
| 2026-12-16 | `00-scaffold` | Initialized engineering scaffold (`AGENTS.md`, `MEMORY.md`, `DECISIONS.md`, `WORKFLOWS.md`, `references/`) tailored to `README.md`, `docs/PRD.md`, `docs/architecture.md`, and Excalidraw diagrams. | ADR-001 to ADR-005 |
| 2026-12-16 | `01-phase1-bootstrap` | Merged `UzerBagban/phase1-infra`, `UzerBagban/phase1-backend`, and `UzerBagban/phase1-frontend` into `main`, deduplicated `.gitignore` rules, and verified all 10 Phase 1 gates pass. | ADR-006 |
| 2026-12-17 | `02-phases2-5-full-mvp` | Completed Phases 2–5: Core/Auth/RBAC, OLTP+Alembic, DuckDB OLAP repository, KPI/Churn/Pricing engines, Cross-Module Event Bus, deterministic seed/training workers, 7 FastAPI routers with SSRF & RBAC guards, and 6-route WCAG 2.1 AA React+TS SPA. Verified 87 backend tests and 17 frontend tests. | ADR-001 to ADR-006 |
| 2026-12-19 | `03-review-loop-ship` | Completed 4-round adversarial `/review-loop` hardening across backend, OLAP/ML engines, event bus, Alembic triggers (`0002`), and 6-route frontend SPA; converged cleanly and squash-merged PR #1 (`3604154`) to `main` (92 backend tests, 22 frontend tests). | ADR-007 |
| 2026-12-19 | `04-phase6-clickhouse-crud-polish` | Implemented ClickHouse `ClickHouseOLAPRepository`, Admin pricing rule CRUD + `/api/users` RBAC APIs & UI (`PricingGuardrailsPage`, `SettingsPage`, `AuditLogPage`), KPI small-sample MAD scaling + 14-day warmup window + duplicate date aggregation, bounded worker `idempotency_key`, schema `StringConstraints` trimming, `app.state.settings` propagation, and `KpiExplorerPage` fallback polish (99 backend tests, 24 frontend tests). | ADR-008 |
