# References — Verified Documentation & Technical Specs

This directory stores verified external technical specifications, API contracts, data schemas, and model/algorithm references used by **Unified Decision Intelligence OS**.

## Rules for Adding Files Here

1. **Verified sources only:** Include only checked, authoritative specifications (e.g., frozen OpenAPI contracts, Holt-Winters / TreeSHAP / counterfactual formulation notes, ClickHouse/DuckDB schema references, OWASP / WCAG checklists). Do not store speculative drafts or unverified snippets.
2. **Traceability:** Every document added here should note its source, version/date, and which module (`/kpis`, `/churn`, `/pricing`, `/audit`, `/settings`, or cross-module bus) it governs.
3. **No secrets or PII:** Never store API keys, `.env` exports, customer data, or production database dumps in `references/`.

## Planned Reference Index

- `api-contracts/` — Frozen OpenAPI / JSON Schema snapshots for `/api/overview`, `/api/kpis`, `/api/churn`, `/api/pricing`, `/api/audit`, `/api/connectors`
- `data-schemas/` — PostgreSQL OLTP DDL & ClickHouse/DuckDB OLAP schema specifications
- `ml-specs/` — Holt-Winters seasonal anomaly detection, XGBoost/TreeSHAP attribution, counterfactual recourse constraints, and pricing floor-breach model specs
- `security-compliance/` — RBAC matrix (`Viewer`, `Analyst`, `CSM`, `Admin`) and append-only `audit_log` event schemas
