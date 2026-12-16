"""Background worker tasks for KPI anomaly scanning and churn precomputation."""

from __future__ import annotations

import argparse
import asyncio
import logging
import uuid
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.engines.churn_decision import (
    DEFAULT_CATEGORY_MAPPINGS,
    ChurnAccountInput,
    ChurnDecisionEngine,
    ChurnFeatureVector,
)
from app.engines.event_bus import AnomalyDetectedEvent, CrossModuleEventBus
from app.engines.kpi_anomaly import KPIAnomalyEngine
from app.models.oltp import Tenant
from app.repositories.olap import AccountSnapshot, DuckDBOLAPRepository

logger = logging.getLogger(__name__)

_DEFAULT_METRICS: tuple[str, ...] = ("gross_margin_pct", "net_revenue_retention")


class KPIScanWorkerResult(BaseModel):
    """Summary of a KPI anomaly scan worker execution."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    metrics_scanned: int
    anomalies_detected: int
    events_published: int
    events_deduplicated: int


class ChurnPrecomputeResult(BaseModel):
    """Summary of a churn precomputation worker execution."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    model_version: str
    accounts_scored: int
    at_risk_accounts: int
    total_expected_save_value: float


class WorkerRunResult(BaseModel):
    """Combined outcome of a full ``run_once`` worker cycle."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    tenant_slug: str
    kpi_scan: KPIScanWorkerResult
    churn_precompute: ChurnPrecomputeResult


def _snapshot_to_churn_input(snapshot: AccountSnapshot) -> ChurnAccountInput:
    """Convert an OLAP ``AccountSnapshot`` into a validated ``ChurnAccountInput``."""
    valid_sizes = DEFAULT_CATEGORY_MAPPINGS["company_size"]
    valid_regions = DEFAULT_CATEGORY_MAPPINGS["region"]
    company_size = snapshot.segment if snapshot.segment in valid_sizes else "mid_market"
    region = snapshot.region if snapshot.region in valid_regions else "na"
    usage = max(0.0, min(100.0, snapshot.usage_score))
    support_hrs = max(1.0, min(72.0, round(72.0 - usage * 0.65, 2)))
    onboarding_pct = max(0.0, min(100.0, round(usage * 0.95, 2)))
    discount_pct = max(0.0, min(100.0, snapshot.discount_pct))

    return ChurnAccountInput(
        tenant_id=snapshot.tenant_id,
        account_id=snapshot.account_id,
        account_name=snapshot.account_name,
        arr=snapshot.arr,
        features=ChurnFeatureVector(
            industry="saas",
            company_size=company_size,
            region=region,
            tenure_months=float(snapshot.tenure_months),
            support_response_hrs=support_hrs,
            onboarding_completion_pct=onboarding_pct,
            seat_utilization_pct=usage,
            discount_pct=discount_pct,
        ),
    )


async def run_kpi_anomaly_scan(
    session: AsyncSession,
    olap_repo: DuckDBOLAPRepository,
    event_bus: CrossModuleEventBus,
    *,
    tenant_id: str,
    metric_names: Sequence[str] = _DEFAULT_METRICS,
    lookback_days: int = 90,
    reference_date: date | None = None,
    z_threshold: float = 2.5,
) -> KPIScanWorkerResult:
    """Scan configured KPI series for anomalies and publish ``anomaly.detected`` events."""
    end_date = reference_date or date.today()
    start_date = end_date - timedelta(days=lookback_days)
    kpi_engine = KPIAnomalyEngine(olap_repo=olap_repo, z_threshold=z_threshold)

    anomalies_detected = 0
    events_published = 0
    events_deduplicated = 0
    correlation_id = f"worker-kpi-scan-{uuid.uuid4().hex[:12]}"

    for metric_name in metric_names:
        report = kpi_engine.detect_from_repository(
            tenant_id=tenant_id,
            metric_name=metric_name,
            start_date=start_date,
            end_date=end_date,
            z_threshold=z_threshold,
        )
        anomalies_detected += len(report.anomalies)
        for point in report.anomalies:
            anomaly_id = f"anom-{metric_name}-{point.metric_date.isoformat()}"
            event = AnomalyDetectedEvent(
                tenant_id=tenant_id,
                correlation_id=correlation_id,
                idempotency_key=f"worker-scan:{tenant_id}:{metric_name}:{point.metric_date.isoformat()}",
                anomaly_id=anomaly_id,
                metric_name=metric_name,
                metric_date=point.metric_date,
                actual=point.actual,
                baseline=point.baseline,
                z_score=point.z_score,
                severity=point.severity,
            )
            pub_res = await event_bus.publish(
                event,
                actor_email="worker@udios.local",
                actor_role="Admin",
            )
            if pub_res.deduplicated:
                events_deduplicated += 1
            else:
                events_published += 1

    await session.commit()
    return KPIScanWorkerResult(
        tenant_id=tenant_id,
        metrics_scanned=len(metric_names),
        anomalies_detected=anomalies_detected,
        events_published=events_published,
        events_deduplicated=events_deduplicated,
    )


async def run_churn_precompute(
    olap_repo: DuckDBOLAPRepository,
    *,
    tenant_id: str,
    registry_dir: str | Path,
    model_version: str | None = None,
    snapshot_date: date | None = None,
) -> ChurnPrecomputeResult:
    """Score all tenant accounts with the verified churn model and update OLAP snapshots."""
    engine = ChurnDecisionEngine.from_registry(registry_dir, version=model_version)
    snapshots = olap_repo.get_accounts(tenant_id)
    if not snapshots:
        return ChurnPrecomputeResult(
            tenant_id=tenant_id,
            model_version=engine.artifact.metadata.model_version,
            accounts_scored=0,
            at_risk_accounts=0,
            total_expected_save_value=0.0,
        )

    inputs = [_snapshot_to_churn_input(snap) for snap in snapshots]
    ranked = engine.rank_queue(inputs)
    by_id = {snap.account_id: snap for snap in snapshots}
    input_by_id = {inp.account_id: inp for inp in inputs}

    updated_snapshots: list[AccountSnapshot] = []
    at_risk = 0
    total_esv = 0.0

    for item in ranked:
        orig = by_id[item.account_id]
        top_driver = orig.top_driver
        if item.churn_probability >= 0.5:
            at_risk += 1
            explanation = engine.explain_account(input_by_id[item.account_id], top_k=1)
            if explanation.top_positive_drivers:
                top_driver = explanation.top_positive_drivers[0].feature

        total_esv += item.expected_save_value
        updated_snapshots.append(
            AccountSnapshot(
                tenant_id=orig.tenant_id,
                account_id=orig.account_id,
                account_name=orig.account_name,
                snapshot_date=snapshot_date or orig.snapshot_date,
                region=orig.region,
                channel=orig.channel,
                segment=orig.segment,
                plan_tier=orig.plan_tier,
                arr=orig.arr,
                churn_probability=round(item.churn_probability, 6),
                saveability=round(item.saveability, 6),
                expected_save_value=round(item.expected_save_value, 2),
                usage_score=orig.usage_score,
                tenure_months=orig.tenure_months,
                seats=orig.seats,
                discount_pct=orig.discount_pct,
                top_driver=top_driver,
            )
        )

    olap_repo.upsert_account_snapshots(updated_snapshots)
    return ChurnPrecomputeResult(
        tenant_id=tenant_id,
        model_version=engine.artifact.metadata.model_version,
        accounts_scored=len(updated_snapshots),
        at_risk_accounts=at_risk,
        total_expected_save_value=round(total_esv, 2),
    )


async def run_once(
    *,
    settings: Settings | None = None,
    session: AsyncSession | None = None,
    olap_repo: DuckDBOLAPRepository | None = None,
    tenant_slug: str = "acme-saas",
    lookback_days: int = 90,
    reference_date: date | None = None,
) -> WorkerRunResult:
    """Execute one full KPI anomaly scan and churn precompute cycle for ``tenant_slug``."""
    cfg = settings or get_settings()
    owns_db = session is None
    owns_olap = olap_repo is None

    db_manager = DatabaseManager(cfg.database_url) if owns_db else None
    repo = olap_repo if olap_repo is not None else DuckDBOLAPRepository(db_path=cfg.olap_db_path)

    try:
        repo.ensure_schema()
        if session is not None:
            return await _execute_cycle(
                session,
                repo,
                cfg=cfg,
                tenant_slug=tenant_slug,
                lookback_days=lookback_days,
                reference_date=reference_date,
            )

        if db_manager is None:
            raise RuntimeError("db_manager must be initialized when session is None.")
        async with db_manager.session_factory() as managed_session:
            return await _execute_cycle(
                managed_session,
                repo,
                cfg=cfg,
                tenant_slug=tenant_slug,
                lookback_days=lookback_days,
                reference_date=reference_date,
            )
    finally:
        if owns_olap:
            repo.close()
        if db_manager is not None:
            await db_manager.dispose()


async def _execute_cycle(
    session: AsyncSession,
    olap_repo: DuckDBOLAPRepository,
    *,
    cfg: Settings,
    tenant_slug: str,
    lookback_days: int,
    reference_date: date | None,
) -> WorkerRunResult:
    stmt = select(Tenant).where(Tenant.slug == tenant_slug)
    tenant = (await session.execute(stmt)).scalar_one_or_none()
    if tenant is None:
        raise LookupError(f"Tenant with slug {tenant_slug!r} not found.")

    event_bus = CrossModuleEventBus(
        session,
        olap_repo=olap_repo,
        lookback_days=lookback_days,
    )
    kpi_scan = await run_kpi_anomaly_scan(
        session,
        olap_repo,
        event_bus,
        tenant_id=tenant.id,
        lookback_days=lookback_days,
        reference_date=reference_date,
        z_threshold=cfg.kpi_anomaly_z_threshold,
    )
    churn_precompute = await run_churn_precompute(
        olap_repo,
        tenant_id=tenant.id,
        registry_dir=cfg.model_registry_dir,
        snapshot_date=reference_date,
    )
    return WorkerRunResult(
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        kpi_scan=kpi_scan,
        churn_precompute=churn_precompute,
    )


def main() -> None:
    """CLI entrypoint: ``python -m workers.main``."""
    parser = argparse.ArgumentParser(description="Run UDIOS background workers once.")
    parser.add_argument("--tenant-slug", default="acme-saas")
    parser.add_argument("--lookback-days", type=int, default=90)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    result = asyncio.run(
        run_once(
            tenant_slug=args.tenant_slug,
            lookback_days=args.lookback_days,
        )
    )
    logger.info("Worker run complete: %s", result.model_dump_json())


if __name__ == "__main__":
    main()
