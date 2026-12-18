"""Deterministic OLTP/OLAP seed pipeline and churn model training entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.security import Role, hash_password
from app.dependencies import build_olap_repository
from app.engines.churn_decision import (
    ChurnModelArtifact,
    ModelType,
    estimate_saveability,
    train_and_save_churn_model,
)
from app.models.oltp import ConnectorConfig, GuardrailRule, Tenant, User
from app.repositories import (
    AccountSnapshot,
    ClickHouseOLAPRepository,
    DuckDBOLAPRepository,
    KPIFactRecord,
    OLAPRepository,
    SKUChannelRecord,
)


class _SeedOLAPRepository(OLAPRepository, Protocol):
    def upsert_account_snapshots(self, snapshots: list[AccountSnapshot]) -> None: ...

    def upsert_sku_channel_records(self, records: list[SKUChannelRecord]) -> None: ...


logger = logging.getLogger(__name__)

DEFAULT_TENANT_SLUG = "acme-saas"
DEFAULT_TENANT_NAME = "Acme SaaS Corp"
DEFAULT_DEMO_PASSWORD = "UdiosDemo!2026"  # nosec B105
DEFAULT_MODEL_VERSION = "v1.0.0"
DEFAULT_KPI_DAYS = 180

_DEMO_USERS: tuple[tuple[str, str, Role], ...] = (
    ("viewer@udios.local", "Vera Viewer", Role.Viewer),
    ("analyst@udios.local", "Alex Analyst", Role.Analyst),
    ("csm@udios.local", "Casey CSM", Role.CSM),
    ("admin@udios.local", "Ada Admin", Role.Admin),
)

_REGIONS: tuple[str, ...] = ("na", "emea", "apac")
_CHANNELS: tuple[str, ...] = ("direct", "partner", "marketplace")
_SEGMENTS: tuple[str, ...] = ("enterprise", "mid_market", "smb")
_PLAN_TIERS: tuple[str, ...] = ("scale", "growth", "starter")


class SeedResult(BaseModel):
    """Summary of seeded OLTP, OLAP, and model registry artifacts."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    tenant_slug: str
    users_created: int
    guardrail_rules_created: int
    connectors_created: int
    kpi_facts_upserted: int
    accounts_upserted: int
    sku_records_upserted: int
    model_version: str
    model_artifact_path: str
    model_sha256: str


async def _ensure_tenant(session: AsyncSession, slug: str, name: str) -> Tenant:
    stmt = select(Tenant).where(Tenant.slug == slug)
    tenant = (await session.execute(stmt)).scalar_one_or_none()
    if tenant is not None:
        return tenant

    tenant = Tenant(
        name=name,
        slug=slug,
        is_active=True,
        settings_json={"currency": "USD", "fiscal_year_start_month": 1},
    )
    session.add(tenant)
    await session.flush()
    return tenant


async def _ensure_demo_users(
    session: AsyncSession,
    tenant_id: str,
    demo_password: str,
) -> tuple[int, str]:
    created = 0
    admin_id = ""
    for email, full_name, role in _DEMO_USERS:
        stmt = select(User).where(User.tenant_id == tenant_id, User.email == email)
        existing = (await session.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            if role == Role.Admin:
                admin_id = existing.id
            continue

        user = User(
            tenant_id=tenant_id,
            email=email,
            full_name=full_name,
            password_hash=hash_password(demo_password),
            role=role.value,
            is_active=True,
        )
        session.add(user)
        await session.flush()
        created += 1
        if role == Role.Admin:
            admin_id = user.id
    return created, admin_id


async def _ensure_guardrail_rules(
    session: AsyncSession,
    tenant_id: str,
    admin_id: str | None,
) -> int:
    rule_specs: tuple[tuple[str, str, str, str, float, float, Decimal], ...] = (
        (
            "Direct Enterprise Margin Floor",
            "direct",
            "enterprise",
            "scale",
            68.0,
            20.0,
            Decimal("320.0000"),
        ),
        (
            "Partner Channel Margin Defense",
            "partner",
            "all",
            "all",
            58.0,
            25.0,
            Decimal("240.0000"),
        ),
        (
            "Marketplace Standard Margin Guardrail",
            "marketplace",
            "mid_market",
            "growth",
            62.0,
            18.0,
            Decimal("190.0000"),
        ),
    )
    created = 0
    for name, channel, segment, plan_tier, min_margin, max_disc, cost_floor in rule_specs:
        stmt = select(GuardrailRule).where(
            GuardrailRule.tenant_id == tenant_id,
            GuardrailRule.name == name,
        )
        if (await session.execute(stmt)).scalar_one_or_none() is not None:
            continue

        session.add(
            GuardrailRule(
                tenant_id=tenant_id,
                name=name,
                description=f"Automated margin guardrail for {channel} channel ({segment}).",
                channel=channel,
                segment=segment,
                plan_tier=plan_tier,
                min_gross_margin_pct=min_margin,
                max_discount_pct=max_disc,
                cost_floor=cost_floor,
                requires_approval=True,
                is_active=True,
                created_by=admin_id or None,
            )
        )
        created += 1
    await session.flush()
    return created


async def _ensure_connectors(
    session: AsyncSession,
    tenant_id: str,
    admin_id: str | None,
) -> int:
    connector_specs: tuple[tuple[str, str, dict[str, str], str], ...] = (
        (
            "ERP CSV Ledger Drop",
            "csv",
            {"delimiter": ",", "encoding": "utf-8", "target_table": "kpi_fact_daily"},
            "0 */6 * * *",
        ),
        (
            "Billing Metrics REST API",
            "rest",
            {"endpoint": "https://api.example.invalid/v1/billing-metrics", "auth_type": "bearer"},
            "0 * * * *",
        ),
    )
    created = 0
    for name, ctype, cfg_json, schedule in connector_specs:
        stmt = select(ConnectorConfig).where(
            ConnectorConfig.tenant_id == tenant_id,
            ConnectorConfig.name == name,
        )
        if (await session.execute(stmt)).scalar_one_or_none() is not None:
            continue

        session.add(
            ConnectorConfig(
                tenant_id=tenant_id,
                name=name,
                connector_type=ctype,
                config_json=cfg_json,
                refresh_schedule=schedule,
                is_enabled=True,
                last_sync_status="success",
                created_by=admin_id or None,
            )
        )
        created += 1
    await session.flush()
    return created


def _build_kpi_facts(
    tenant_id: str,
    *,
    end_date: date,
    days: int = DEFAULT_KPI_DAYS,
    random_state: int = 42,
) -> list[KPIFactRecord]:
    rng = np.random.default_rng(random_state)
    start_date = end_date - timedelta(days=days - 1)
    records: list[KPIFactRecord] = []

    slice_combos: tuple[tuple[str, str, str, str], ...] = (
        ("na", "direct", "enterprise", "scale"),
        ("emea", "partner", "mid_market", "growth"),
        ("apac", "marketplace", "smb", "starter"),
    )

    for day_idx in range(days):
        metric_date = start_date + timedelta(days=day_idx)
        weekly_wave = math.sin(2.0 * math.pi * (day_idx % 7) / 7.0)
        is_recent_drop = day_idx == days - 2

        for slice_idx, (region, channel, segment, plan_tier) in enumerate(slice_combos):
            # Gross margin % (inject a deterministic drop on partner channel near end_date)
            base_margin = 71.0 - slice_idx * 3.5 + 1.2 * weekly_wave
            if is_recent_drop and channel == "partner":
                margin_val = base_margin - 16.5
            else:
                margin_val = base_margin + float(rng.normal(0.0, 0.35))
            records.append(
                KPIFactRecord(
                    tenant_id=tenant_id,
                    metric_date=metric_date,
                    metric_name="gross_margin_pct",
                    region=region,
                    channel=channel,
                    segment=segment,
                    plan_tier=plan_tier,
                    metric_value=round(margin_val, 4),
                )
            )

            # Net Revenue Retention %
            nrr_base = 114.0 - slice_idx * 4.0 + 0.8 * weekly_wave
            nrr_val = nrr_base + float(rng.normal(0.0, 0.4))
            records.append(
                KPIFactRecord(
                    tenant_id=tenant_id,
                    metric_date=metric_date,
                    metric_name="net_revenue_retention",
                    region=region,
                    channel=channel,
                    segment=segment,
                    plan_tier=plan_tier,
                    metric_value=round(nrr_val, 4),
                )
            )

            # Daily revenue ($)
            rev_base = 45000.0 - slice_idx * 11000.0 + 1800.0 * weekly_wave
            rev_val = max(1000.0, rev_base + float(rng.normal(0.0, 350.0)))
            records.append(
                KPIFactRecord(
                    tenant_id=tenant_id,
                    metric_date=metric_date,
                    metric_name="daily_revenue",
                    region=region,
                    channel=channel,
                    segment=segment,
                    plan_tier=plan_tier,
                    metric_value=round(rev_val, 2),
                )
            )

    return records


def _build_account_snapshots(
    tenant_id: str,
    *,
    snapshot_date: date,
    random_state: int = 42,
    count: int = 24,
) -> list[AccountSnapshot]:
    rng = np.random.default_rng(random_state + 100)
    top_drivers = (
        "support_response_hrs",
        "seat_utilization_pct",
        "onboarding_completion_pct",
        "discount_pct",
    )
    snapshots: list[AccountSnapshot] = []

    for idx in range(count):
        region = _REGIONS[idx % len(_REGIONS)]
        channel = _CHANNELS[idx % len(_CHANNELS)]
        segment = _SEGMENTS[idx % len(_SEGMENTS)]
        plan_tier = _PLAN_TIERS[idx % len(_PLAN_TIERS)]

        base_arr = {"enterprise": 160000.0, "mid_market": 68000.0, "smb": 22000.0}[segment]
        arr = round(base_arr * float(rng.uniform(0.75, 1.35)), 2)

        # Make every 3rd account clearly at-risk so queue & cascades have rich candidates.
        is_high_risk = idx % 3 == 1
        churn_prob = (
            round(float(rng.uniform(0.62, 0.89)), 4)
            if is_high_risk
            else round(float(rng.uniform(0.08, 0.42)), 4)
        )
        usage_score = (
            round(float(rng.uniform(22.0, 48.0)), 2)
            if is_high_risk
            else round(float(rng.uniform(62.0, 94.0)), 2)
        )
        tenure_months = int(rng.integers(4, 48))
        seats = int(rng.integers(10, 250))
        discount_pct = round(float(rng.uniform(5.0, 28.0)), 2)
        saveability = round(float(rng.uniform(0.45, 0.88)), 4)
        esv = round(arr * churn_prob * saveability, 2)

        snapshots.append(
            AccountSnapshot(
                tenant_id=tenant_id,
                account_id=f"acct-{idx + 1:03d}",
                account_name=f"Acme Customer {idx + 1:02d}",
                snapshot_date=snapshot_date,
                region=region,
                channel=channel,
                segment=segment,
                plan_tier=plan_tier,
                arr=arr,
                churn_probability=churn_prob,
                saveability=saveability,
                expected_save_value=esv,
                usage_score=usage_score,
                tenure_months=tenure_months,
                seats=seats,
                discount_pct=discount_pct,
                top_driver=top_drivers[idx % len(top_drivers)],
            )
        )
    return snapshots


def _build_sku_channel_records(tenant_id: str, *, effective_date: date) -> list[SKUChannelRecord]:
    specs: tuple[tuple[str, str, str, float, float, float, float], ...] = (
        ("sku-core-01", "Decision OS Core", "direct", 1200.0, 260.0, 2.0, 10.0),
        ("sku-core-01", "Decision OS Core", "partner", 1200.0, 260.0, 12.0, 22.0),
        ("sku-core-01", "Decision OS Core", "marketplace", 1200.0, 260.0, 15.0, 12.0),
        ("sku-ml-02", "Churn Intelligence Add-on", "direct", 850.0, 190.0, 2.0, 8.0),
        ("sku-ml-02", "Churn Intelligence Add-on", "partner", 850.0, 190.0, 14.0, 38.0),
        ("sku-olap-03", "OLAP Unlimited Pack", "direct", 2400.0, 520.0, 2.5, 12.0),
        ("sku-olap-03", "OLAP Unlimited Pack", "partner", 2400.0, 520.0, 12.0, 28.0),
        ("sku-olap-03", "OLAP Unlimited Pack", "marketplace", 2400.0, 520.0, 15.0, 34.0),
    )
    records: list[SKUChannelRecord] = []
    for sku_id, sku_name, channel, list_price, unit_cost, fee_pct, discount_pct in specs:
        net_price = round(list_price * (1.0 - discount_pct / 100.0), 4)
        channel_fee = net_price * (fee_pct / 100.0)
        cost_floor = round(unit_cost / max(1e-6, (1.0 - fee_pct / 100.0)) * 1.15, 4)
        contribution = net_price - channel_fee - unit_cost
        margin_pct = round((contribution / net_price) * 100.0, 4) if net_price > 0 else 0.0
        is_breach = net_price < cost_floor or margin_pct < 50.0
        records.append(
            SKUChannelRecord(
                tenant_id=tenant_id,
                sku_id=sku_id,
                sku_name=sku_name,
                channel=channel,
                list_price=list_price,
                unit_cost=unit_cost,
                channel_fee_pct=fee_pct,
                discount_pct=discount_pct,
                net_price=net_price,
                cost_floor=cost_floor,
                margin_pct=margin_pct,
                is_floor_breach=is_breach,
                effective_date=effective_date,
            )
        )
    return records


def train_default_churn_model(
    registry_dir: str | Path,
    *,
    version: str = DEFAULT_MODEL_VERSION,
    n_samples: int = 400,
    random_state: int = 42,
    model_type: ModelType = "xgboost",
) -> ChurnModelArtifact:
    """Train and persist the deterministic SHA-256 verified churn model bundle."""
    return train_and_save_churn_model(
        registry_dir,
        version=version,
        n_samples=n_samples,
        random_state=random_state,
        model_type=model_type,
    )


async def seed_and_train(
    session: AsyncSession,
    olap_repo: _SeedOLAPRepository,
    *,
    model_registry_dir: str | Path,
    tenant_slug: str = DEFAULT_TENANT_SLUG,
    tenant_name: str = DEFAULT_TENANT_NAME,
    demo_password: str = DEFAULT_DEMO_PASSWORD,
    model_version: str = DEFAULT_MODEL_VERSION,
    kpi_days: int = DEFAULT_KPI_DAYS,
    reference_date: date | None = None,
    random_state: int = 42,
) -> SeedResult:
    """Deterministically seed OLTP, DuckDB OLAP, and train the versioned churn model."""
    ref_date = reference_date or date.today()
    olap_repo.ensure_schema()

    tenant = await _ensure_tenant(session, tenant_slug, tenant_name)
    users_created, admin_id = await _ensure_demo_users(session, tenant.id, demo_password)
    rules_created = await _ensure_guardrail_rules(session, tenant.id, admin_id)
    connectors_created = await _ensure_connectors(session, tenant.id, admin_id)
    await session.commit()

    kpi_facts = _build_kpi_facts(
        tenant.id,
        end_date=ref_date,
        days=kpi_days,
        random_state=random_state,
    )
    olap_repo.upsert_kpi_facts(kpi_facts)

    accounts = _build_account_snapshots(
        tenant.id,
        snapshot_date=ref_date,
        random_state=random_state,
    )
    olap_repo.upsert_account_snapshots(accounts)

    sku_records = _build_sku_channel_records(tenant.id, effective_date=ref_date)
    olap_repo.upsert_sku_channel_records(sku_records)

    artifact = train_default_churn_model(
        model_registry_dir,
        version=model_version,
        random_state=random_state,
    )

    # Keep estimate_saveability referenced cleanly if needed by callers
    _ = estimate_saveability

    return SeedResult(
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        users_created=users_created,
        guardrail_rules_created=rules_created,
        connectors_created=connectors_created,
        kpi_facts_upserted=len(kpi_facts),
        accounts_upserted=len(accounts),
        sku_records_upserted=len(sku_records),
        model_version=artifact.metadata.model_version,
        model_artifact_path=str(artifact.artifact_path),
        model_sha256=artifact.metadata.sha256,
    )


async def _run_cli(settings: Settings, tenant_slug: str, model_version: str) -> SeedResult:
    db_manager = DatabaseManager(settings.database_url)
    olap_repo = build_olap_repository(settings)
    try:
        async with db_manager.session_factory() as session:
            return await seed_and_train(
                session,
                olap_repo,
                model_registry_dir=settings.model_registry_dir,
                tenant_slug=tenant_slug,
                model_version=model_version,
            )
    finally:
        if isinstance(olap_repo, (DuckDBOLAPRepository, ClickHouseOLAPRepository)):
            olap_repo.close()
        await db_manager.dispose()


def main() -> None:
    """CLI entrypoint: ``python -m workers.seed_and_train``."""
    parser = argparse.ArgumentParser(description="Seed OLTP/OLAP data and train churn model.")
    parser.add_argument("--tenant-slug", default=DEFAULT_TENANT_SLUG)
    parser.add_argument("--model-version", default=DEFAULT_MODEL_VERSION)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    result = asyncio.run(_run_cli(settings, args.tenant_slug, args.model_version))
    logger.info("Seed complete: %s", result.model_dump_json())


if __name__ == "__main__":
    main()
