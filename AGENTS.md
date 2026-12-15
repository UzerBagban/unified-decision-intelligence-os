# AGENTS.md — Engineering Rules, Roles & Quality Gates

Engineering governance for **Unified Decision Intelligence OS** (React + TypeScript SPA, FastAPI gateway, ML/OLAP domain engines, PostgreSQL OLTP, ClickHouse/DuckDB OLAP, Redis cache).

---

## 1. Core Engineering Rules

1. **Read before editing:** Inspect target files, callers, schemas, and tests before modifying any module.
2. **Simplicity & reuse first:** Do not add speculative abstractions, duplicate helpers, or parallel implementations. Reuse existing routers, schemas, domain engines, and UI primitives.
3. **Contract-first boundaries:** API schemas (Pydantic v2) and TypeScript client types must stay aligned across `/api/overview`, `/api/kpis`, `/api/churn`, `/api/pricing`, `/api/audit`, and `/api/connectors`.
4. **Immutable auditability:** Every pricing override, rule change, CS playbook assignment, and investigation action must emit an append-only record to `audit_log` with actor, timestamp, rationale, and entity IDs.
5. **Tenant & RBAC isolation:** Every endpoint and OLAP query must enforce tenant/workspace scoping and role permissions (`Viewer`, `Analyst`, `CSM`, `Admin`). Never trust client-supplied role or tenant claims without server verification.
6. **Async heavy compute:** Holt-Winters baseline scans, dimensional Pareto queries, TreeSHAP explanations, and counterfactual recourse searches must execute in background workers or cached paths—never block the FastAPI event loop.
7. **Deterministic ML & recourse:** Version `.joblib` model artifacts alongside training metadata; keep firmographic features locked during counterfactual recourse optimization so recommendations remain actionable.
8. **No fabricated evidence:** Report only verified command outputs, file paths, symbol names, and test runs observed after the final edit.

---

## 2. Coding Standards

### Backend & Domain Engines (Python / FastAPI / Workers)
- **Python version:** 3.11+ with strict type annotations on all public functions, Pydantic schemas, and worker payloads.
- **Formatting & linting:** Ruff (`ruff check`, `ruff format --check`) with zero errors; strict `mypy` / `pyright` type checking on API and domain packages.
- **Layering:** Thin FastAPI routers (validation, auth/RBAC, response mapping) -> domain services/engines (`kpi_anomaly`, `churn_decision`, `pricing_guardrail`, `event_bus`) -> repository/storage adapters (PostgreSQL OLTP, ClickHouse/DuckDB OLAP, Redis).
- **SQL & OLAP safety:** Use parameterized queries only; never interpolate user-controlled dimensions, filters, or identifiers into SQL strings (allowlist valid drill-down dimensions such as `region`, `channel`, `segment`, `plan_tier`).

### Frontend (React + TypeScript SPA)
- **Strict TypeScript:** `strict: true`, no implicit `any`, no unvalidated `as` casts across API boundaries.
- **Routing & URL state:** Keep the 6 top-level routes (`/`, `/kpis`, `/churn`, `/pricing`, `/audit`, `/settings`) synchronized with global workspace/date-range state and deep-link query params (`?account_id=...`, `?anomaly_id=...`).
- **Component hygiene:** Small, composable functional components; separate data-fetching/query hooks from presentational charts/tables; handle loading, empty, and error states explicitly.

### Cross-Module Events
- Emit typed domain events (`anomaly.detected`, `guardrail.breached`, `churn.risk_spiked`) with correlation IDs and idempotency keys so downstream workflows and `audit_log` entries stay traceable without duplicate side effects.

---

## 3. Five Agent Roles (Delivery Pipeline)

Work progresses sequentially through five explicit roles (with handoff artifacts):

| Stage | Role | Responsibilities | Required Output / Handoff |
| :--- | :--- | :--- | :--- |
| **1** | **Design** | Clarify user workflows across the 6 pages, UX states, empty/error states, accessibility requirements, and domain acceptance criteria against `docs/PRD.md`. | Feature brief, UI/UX interaction spec, acceptance criteria. |
| **2** | **Architecture** | Define API contracts, OLTP/OLAP schema changes, event-bus contracts, RBAC rules, caching keys, and model-artifact interfaces against `docs/architecture.md`. | Architecture note / ADR in `DECISIONS.md`, interface/schema definitions. |
| **3** | **Development** | Implement backend, ML/OLAP engines, background workers, and React/TS UI cleanly within scoped boundaries, accompanied by unit and integration tests. | Scoped diff, passing local checks, updated `MEMORY.md` if conventions evolve. |
| **4** | **QA** | Independently verify functional behavior, edge cases, cross-module triggers, RBAC enforcement, accessibility, OWASP checks, and regression suites after final edits. | Verification report with exact commands run and observed pass/fail evidence. |
| **5** | **Deployment** | Verify environment config, DB migrations, model registry artifacts, container/service health checks, observability hooks, and rollback readiness. | Release checklist, migration/smoke verification, deployment log. |

---

## 4. Engineering Standards & Release Gates

No change is complete until all applicable gates pass after the last relevant edit:

### Design & Architecture Principles (SOLID)
- **Single Responsibility:** Separate HTTP routing, domain scoring/guardrail logic, event dispatch, and persistence adapters.
- **Open/Closed:** Add new connectors, anomaly detectors, or guardrail rules via typed interfaces/registries without rewriting core dispatchers.
- **Liskov Substitution:** OLAP adapters (ClickHouse vs. DuckDB) and connector drivers must honor identical query/error contracts.
- **Interface Segregation:** Keep per-domain router dependencies and UI component props minimal and focused.
- **Dependency Inversion:** Domain engines depend on repository/bus abstractions rather than concrete DB drivers or HTTP frameworks.

### Security (OWASP Top 10 Baseline)
- **Broken Access Control (A01):** Enforce RBAC (`Viewer`, `Analyst`, `CSM`, `Admin`) and tenant isolation server-side on every route and deep link.
- **Cryptographic / Auth Failures (A02/A07):** Use strong JWT/session validation, short-lived tokens, secure cookie flags, and hashed secrets; never commit `.env` or credentials.
- **Injection (A03):** Parameterized OLTP/OLAP queries, dimension allowlists, and strict Pydantic validation on all inputs (especially CSV/REST connector ingestion and SQL drill-down filters).
- **Insecure Design & Integrity (A04/A08):** Require approval-queue state transitions and append-only audit records for pricing overrides; verify `.joblib` artifact integrity/versioning before loading.
- **SSRF / Connectors (A10):** Validate and restrict outbound REST connector URLs (block link-local/private metadata IPs, enforce timeouts and payload limits).
- **Logging & Monitoring (A09):** Log security-relevant events (auth failures, RBAC denials, rule/override approvals) without leaking PII or tokens.

### Accessibility (WCAG 2.1 AA)
- Semantic HTML landmarks (`nav`, `main`, `header`), keyboard-navigable tables/drawers/modals, visible focus indicators, `aria-label` / `aria-live` announcements for async anomaly scans and queue updates, color contrast >= 4.5:1 (never convey anomaly/breach severity by color alone—pair with icons/text badges), and accessible table/chart summaries.

### Automated Verification Gates
1. **Automated Tests:** Unit tests (engines, calculators, recourse constraints, RBAC guards), API integration tests (FastAPI `TestClient`/Postgres/DuckDB fixtures), and frontend component/E2E route tests (`pytest`, `vitest`/`playwright`).
2. **Linting:** Backend (`ruff check`, `ruff format --check`) and Frontend (`eslint`, `prettier --check` or repo-configured formatter).
3. **Type Checking:** Backend (`mypy` / `pyright`) and Frontend (`tsc --noEmit`).
4. **Security Checks:** Dependency & static security scans (`pip-audit`, `bandit`, `npm audit --audit-level=high`, secret scanning) before release.
