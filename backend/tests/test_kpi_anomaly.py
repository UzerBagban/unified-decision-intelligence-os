"""Unit and integration tests for the KPI Anomaly Engine."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import duckdb
import pytest

from app.engines.kpi_anomaly import (
    ALLOWED_DIMENSIONS,
    KPIAnomalyEngine,
    KPIObservation,
    ParetoContributor,
    _classify_severity,
)

# Use Phase 2 modules when merged into the branch; otherwise provide compatible
# in-test DuckDB and in-memory cache implementations matching their contracts.
try:
    from app.repositories.olap import (  # type: ignore[import-not-found]
        DuckDBOLAPRepository,
        KPIFactRecord,
    )
except ImportError:

    class KPIFactRecord:  # type: ignore[no-redef]
        """Minimal KPIFactRecord test double matching app.repositories.olap."""

        def __init__(
            self,
            *,
            tenant_id: str,
            metric_date: date,
            metric_name: str,
            region: str,
            channel: str,
            segment: str,
            plan_tier: str,
            metric_value: float,
        ) -> None:
            self.tenant_id = tenant_id
            self.metric_date = metric_date
            self.metric_name = metric_name
            self.region = region
            self.channel = channel
            self.segment = segment
            self.plan_tier = plan_tier
            self.metric_value = metric_value

    class DuckDBOLAPRepository:  # type: ignore[no-redef]
        """DuckDB-backed OLAP repository matching app.repositories.olap contracts."""

        def __init__(self, db_path: str = ":memory:") -> None:
            self._conn = duckdb.connect(db_path)
            self.pareto_query_count = 0

        def ensure_schema(self) -> None:
            """Create the kpi_fact_daily analytical table."""
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kpi_fact_daily (
                    tenant_id VARCHAR NOT NULL,
                    metric_date DATE NOT NULL,
                    metric_name VARCHAR NOT NULL,
                    region VARCHAR NOT NULL,
                    channel VARCHAR NOT NULL,
                    segment VARCHAR NOT NULL,
                    plan_tier VARCHAR NOT NULL,
                    metric_value DOUBLE NOT NULL,
                    PRIMARY KEY (
                        tenant_id, metric_date, metric_name,
                        region, channel, segment, plan_tier
                    )
                )
                """
            )

        def upsert_kpi_facts(self, records: Sequence[KPIFactRecord]) -> None:
            """Insert or replace daily KPI fact rows."""
            rows = [
                (
                    r.tenant_id,
                    r.metric_date,
                    r.metric_name,
                    r.region,
                    r.channel,
                    r.segment,
                    r.plan_tier,
                    r.metric_value,
                )
                for r in records
            ]
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO kpi_fact_daily (
                    tenant_id, metric_date, metric_name,
                    region, channel, segment, plan_tier, metric_value
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

        def get_kpi_series(
            self,
            tenant_id: str,
            metric_name: str,
            start_date: date,
            end_date: date,
            dimension_filters: dict[str, str] | None = None,
        ) -> list[KPIObservation]:
            """Return ordered daily KPI totals scoped to a tenant and optional filters."""
            filters = dimension_filters or {}
            for key in filters:
                if key not in ALLOWED_DIMENSIONS:
                    raise ValueError(f"Unsupported dimension {key!r}")
            rows = self._conn.execute(
                """
                SELECT metric_date, SUM(metric_value) AS total_value
                FROM kpi_fact_daily
                WHERE tenant_id = ?
                  AND metric_name = ?
                  AND metric_date >= ?
                  AND metric_date <= ?
                  AND (CAST(? AS VARCHAR) IS NULL OR region = CAST(? AS VARCHAR))
                  AND (CAST(? AS VARCHAR) IS NULL OR channel = CAST(? AS VARCHAR))
                  AND (CAST(? AS VARCHAR) IS NULL OR segment = CAST(? AS VARCHAR))
                  AND (CAST(? AS VARCHAR) IS NULL OR plan_tier = CAST(? AS VARCHAR))
                GROUP BY metric_date
                ORDER BY metric_date ASC
                """,
                (
                    tenant_id,
                    metric_name,
                    start_date,
                    end_date,
                    filters.get("region"),
                    filters.get("region"),
                    filters.get("channel"),
                    filters.get("channel"),
                    filters.get("segment"),
                    filters.get("segment"),
                    filters.get("plan_tier"),
                    filters.get("plan_tier"),
                ),
            ).fetchall()
            return [KPIObservation(metric_date=row[0], value=float(row[1])) for row in rows]

        def get_dimensional_pareto(
            self,
            tenant_id: str,
            metric_name: str,
            dimension: str,
            target_date: date,
            baseline_start: date,
            baseline_end: date,
        ) -> list[ParetoContributor]:
            """Compute Pareto contributors from kpi_fact_daily via DuckDB SQL."""
            if dimension not in ALLOWED_DIMENSIONS:
                raise ValueError(f"Unsupported dimension {dimension!r}")
            self.pareto_query_count += 1
            rows = self._conn.execute(
                """
                WITH daily_by_dim AS (
                    SELECT
                        CASE CAST(? AS VARCHAR)
                            WHEN 'region' THEN region
                            WHEN 'channel' THEN channel
                            WHEN 'segment' THEN segment
                            WHEN 'plan_tier' THEN plan_tier
                        END AS dimension_value,
                        metric_date,
                        SUM(metric_value) AS day_value
                    FROM kpi_fact_daily
                    WHERE tenant_id = ?
                      AND metric_name = ?
                      AND (metric_date = ? OR (metric_date >= ? AND metric_date <= ?))
                    GROUP BY 1, metric_date
                )
                SELECT
                    dimension_value,
                    COALESCE(
                        SUM(CASE WHEN metric_date = ? THEN day_value ELSE 0.0 END),
                        0.0
                    ) AS current_value,
                    COALESCE(
                        AVG(CASE WHEN metric_date >= ? AND metric_date <= ? THEN day_value END),
                        0.0
                    ) AS baseline_value
                FROM daily_by_dim
                GROUP BY dimension_value
                """,
                (
                    dimension,
                    tenant_id,
                    metric_name,
                    target_date,
                    baseline_start,
                    baseline_end,
                    target_date,
                    baseline_start,
                    baseline_end,
                ),
            ).fetchall()

            entries = [
                (str(row[0]), float(row[1]), float(row[2]), float(row[1]) - float(row[2]))
                for row in rows
            ]
            entries.sort(key=lambda item: (-abs(item[3]), item[0]))
            total_abs = sum(abs(item[3]) for item in entries)
            running = 0.0
            result: list[ParetoContributor] = []
            for dim_val, cur_val, base_val, delta in entries:
                delta_pct = (delta / abs(base_val) * 100.0) if base_val != 0.0 else 0.0
                contrib_pct = (abs(delta) / total_abs * 100.0) if total_abs > 0.0 else 0.0
                running = min(100.0, running + contrib_pct)
                result.append(
                    ParetoContributor(
                        dimension=dimension,
                        dimension_value=dim_val,
                        current_value=cur_val,
                        baseline_value=base_val,
                        delta=delta,
                        delta_pct=delta_pct,
                        contribution_pct=contrib_pct,
                        cumulative_pct=running,
                    )
                )
            return result


try:
    from app.core.cache import InMemoryCache  # type: ignore[import-not-found]
except ImportError:

    class InMemoryCache:  # type: ignore[no-redef]
        """In-memory CacheBackend implementation for unit/integration testing."""

        def __init__(self) -> None:
            self._store: dict[str, tuple[str, int]] = {}
            self.hits = 0
            self.misses = 0

        def get(self, key: str) -> str | None:
            """Fetch cached string by key and track hit/miss counts."""
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            self.hits += 1
            return entry[0]

        def set(self, key: str, value: str, ttl_seconds: int = 300) -> None:
            """Store cached string under key."""
            self._store[key] = (value, ttl_seconds)


def _make_weekly_series(
    days: int = 28,
    *,
    start: date = date(2026, 10, 1),
    base: float = 1000.0,
    inject: dict[int, float] | None = None,
) -> list[tuple[date, float]]:
    """Build a deterministic weekly-seasonal daily series with optional day overrides."""
    weekly_pattern = (0.0, 40.0, 80.0, 50.0, 20.0, -90.0, -100.0)
    points: list[tuple[date, float]] = []
    for idx in range(days):
        val = base + idx * 1.5 + weekly_pattern[idx % 7]
        if inject and idx in inject:
            val += inject[idx]
        points.append((start + timedelta(days=idx), val))
    return points


def test_holt_winters_detects_injected_spike_and_drop() -> None:
    """Holt-Winters detects injected spike and drop with |Z| > 2.5 and expected bounds."""
    engine = KPIAnomalyEngine(z_threshold=2.5, seasonal_periods=7)
    spike_series = _make_weekly_series(days=28, inject={24: 1200.0})

    spike_report = engine.detect_anomalies("tenant-a", "daily_revenue", spike_series)
    assert spike_report.tenant_id == "tenant-a"
    assert spike_report.metric_name == "daily_revenue"
    assert spike_report.method == "holt_winters"
    assert spike_report.z_threshold == 2.5
    assert len(spike_report.points) == 28

    spike_point = spike_report.points[24]
    assert spike_point.is_anomaly is True
    assert spike_point.z_score > 2.5
    assert spike_point.severity == "critical"
    assert spike_point.actual > spike_point.upper_bound
    assert spike_point.lower_bound < spike_point.baseline < spike_point.upper_bound
    assert spike_point.residual == pytest.approx(spike_point.actual - spike_point.baseline)
    assert spike_point in spike_report.anomalies

    drop_series = _make_weekly_series(days=28, inject={25: -950.0})
    drop_report = engine.detect_anomalies("tenant-a", "daily_revenue", drop_series)
    assert drop_report.method == "holt_winters"
    drop_point = drop_report.points[25]
    assert drop_point.is_anomaly is True
    assert drop_point.z_score < -2.5
    assert drop_point.severity == "critical"
    assert drop_point.actual < drop_point.lower_bound
    assert drop_point.residual < 0.0


def test_holt_winters_multiplicative_and_non_positive_fallback() -> None:
    """Multiplicative mode runs on positive series and falls back safely on non-positive values."""
    engine = KPIAnomalyEngine(seasonal="mul", seasonal_periods=7)
    positive_series = _make_weekly_series(days=28, base=500.0, inject={23: 700.0})
    pos_report = engine.detect_anomalies("tenant-a", "orders", positive_series)
    assert pos_report.method == "holt_winters"
    assert pos_report.points[23].is_anomaly is True

    non_positive_series = _make_weekly_series(days=28, base=0.0, inject={22: -500.0})
    neg_report = engine.detect_anomalies("tenant-a", "net_margin", non_positive_series)
    assert neg_report.method == "holt_winters"
    assert neg_report.points[22].is_anomaly is True


def test_severity_classification_boundaries() -> None:
    """Verify normal, warning, and critical classification boundaries."""
    assert _classify_severity(2.5, 2.5) == "normal"
    assert _classify_severity(2.51, 2.5) == "warning"
    assert _classify_severity(3.49, 2.5) == "warning"
    assert _classify_severity(3.5, 2.5) == "critical"
    assert _classify_severity(4.2, 3.0) == "critical"
    assert _classify_severity(3.5, 3.0) == "warning"


def test_short_series_and_flat_series_fallbacks() -> None:
    """Short (<14 points), empty, single-point, and flat series use rolling_fallback cleanly."""
    engine = KPIAnomalyEngine(z_threshold=2.5, seasonal_periods=7)

    empty_report = engine.detect_anomalies("tenant-a", "mrr", [])
    assert empty_report.method == "rolling_fallback"
    assert empty_report.points == []
    assert empty_report.anomalies == []

    single_report = engine.detect_anomalies("tenant-a", "mrr", [(date(2026, 11, 1), 100.0)])
    assert single_report.method == "rolling_fallback"
    assert len(single_report.points) == 1
    assert single_report.points[0].z_score == 0.0
    assert single_report.points[0].is_anomaly is False
    assert single_report.points[0].severity == "normal"

    short_series = [(date(2026, 11, 1) + timedelta(days=i), 100.0) for i in range(10)]
    short_series.append((date(2026, 11, 11), 600.0))
    short_report = engine.detect_anomalies("tenant-a", "mrr", short_series)
    assert short_report.method == "rolling_fallback"
    assert len(short_report.points) == 11
    assert short_report.points[-1].is_anomaly is True
    assert short_report.points[-1].z_score > 2.5

    flat_series = [(date(2026, 11, 1) + timedelta(days=i), 250.0) for i in range(21)]
    flat_report = engine.detect_anomalies("tenant-a", "mrr", flat_series)
    assert flat_report.method == "rolling_fallback"
    assert flat_report.anomalies == []
    for pt in flat_report.points:
        assert pt.z_score == 0.0
        assert pt.lower_bound == pt.baseline == pt.upper_bound == 250.0
        assert pt.severity == "normal"


def test_input_sorting_and_validation_errors() -> None:
    """Unsorted series are ordered chronologically and invalid inputs raise ValueError."""
    engine = KPIAnomalyEngine()
    unsorted = list(reversed(_make_weekly_series(days=16, inject={12: 600.0})))
    report = engine.detect_anomalies("tenant-a", "arr", unsorted)
    dates = [pt.metric_date for pt in report.points]
    assert dates == sorted(dates)
    assert report.points[12].is_anomaly is True

    with pytest.raises(ValueError, match="z_threshold"):
        KPIAnomalyEngine(z_threshold=0.0)
    with pytest.raises(ValueError, match="seasonal_periods"):
        KPIAnomalyEngine(seasonal_periods=1)
    with pytest.raises(ValueError, match="cache_ttl_seconds"):
        KPIAnomalyEngine(cache_ttl_seconds=0)
    with pytest.raises(ValueError, match="tenant_id"):
        engine.detect_anomalies("  ", "arr", unsorted)
    with pytest.raises(ValueError, match="metric_name"):
        engine.detect_anomalies("tenant-a", "", unsorted)
    with pytest.raises(ValueError, match="Non-finite"):
        engine.detect_anomalies("tenant-a", "arr", [(date(2026, 11, 1), math.nan)])


async def test_dimensional_pareto_with_duckdb_and_in_memory_cache() -> None:
    """Verify Pareto drill-down with DuckDBOLAPRepository, InMemoryCache, and tenant scoping."""
    repo = DuckDBOLAPRepository(db_path=":memory:")
    repo.ensure_schema()

    facts = [
        # Baseline days (2026-11-01, 2026-11-02): NA=1000, EMEA=500
        KPIFactRecord(
            tenant_id="tenant-a",
            metric_date=date(2026, 11, 1),
            metric_name="revenue",
            region="NA",
            channel="direct",
            segment="enterprise",
            plan_tier="scale",
            metric_value=1000.0,
        ),
        KPIFactRecord(
            tenant_id="tenant-a",
            metric_date=date(2026, 11, 1),
            metric_name="revenue",
            region="EMEA",
            channel="partner",
            segment="mid_market",
            plan_tier="growth",
            metric_value=500.0,
        ),
        KPIFactRecord(
            tenant_id="tenant-a",
            metric_date=date(2026, 11, 2),
            metric_name="revenue",
            region="NA",
            channel="direct",
            segment="enterprise",
            plan_tier="scale",
            metric_value=1000.0,
        ),
        KPIFactRecord(
            tenant_id="tenant-a",
            metric_date=date(2026, 11, 2),
            metric_name="revenue",
            region="EMEA",
            channel="partner",
            segment="mid_market",
            plan_tier="growth",
            metric_value=500.0,
        ),
        # Target date (2026-11-03): EMEA drops -300, NA gains +100
        KPIFactRecord(
            tenant_id="tenant-a",
            metric_date=date(2026, 11, 3),
            metric_name="revenue",
            region="NA",
            channel="direct",
            segment="enterprise",
            plan_tier="scale",
            metric_value=1100.0,
        ),
        KPIFactRecord(
            tenant_id="tenant-a",
            metric_date=date(2026, 11, 3),
            metric_name="revenue",
            region="EMEA",
            channel="partner",
            segment="mid_market",
            plan_tier="growth",
            metric_value=200.0,
        ),
        # Disjoint tenant-b row to verify tenant-scoped cache isolation
        KPIFactRecord(
            tenant_id="tenant-b",
            metric_date=date(2026, 11, 3),
            metric_name="revenue",
            region="APAC",
            channel="direct",
            segment="enterprise",
            plan_tier="scale",
            metric_value=9999.0,
        ),
    ]
    repo.upsert_kpi_facts(facts)

    cache = InMemoryCache()
    engine = KPIAnomalyEngine(olap_repo=repo, cache=cache)

    first = await engine.drilldown_pareto(
        tenant_id="tenant-a",
        metric_name="revenue",
        dimension="region",
        target_date=date(2026, 11, 3),
        baseline_start=date(2026, 11, 1),
        baseline_end=date(2026, 11, 2),
    )
    assert first.tenant_id == "tenant-a"
    assert first.dimension == "region"
    assert [c.dimension_value for c in first.contributors] == ["EMEA", "NA"]
    assert first.contributors[0].delta == pytest.approx(-300.0)
    assert first.contributors[0].contribution_pct == pytest.approx(75.0)
    assert first.contributors[0].cumulative_pct == pytest.approx(75.0)
    assert first.contributors[1].delta == pytest.approx(100.0)
    assert first.contributors[1].cumulative_pct == pytest.approx(100.0)

    # Spy on repository calls to prove the second call is served from InMemoryCache.
    call_count = 0
    original_pareto = repo.get_dimensional_pareto

    def counted_pareto(*args: Any, **kwargs: Any) -> Any:
        nonlocal call_count
        call_count += 1
        return original_pareto(*args, **kwargs)

    repo.get_dimensional_pareto = counted_pareto  # type: ignore[method-assign]

    second = await engine.drilldown_pareto(
        tenant_id="tenant-a",
        metric_name="revenue",
        dimension="region",
        target_date=date(2026, 11, 3),
        baseline_start=date(2026, 11, 1),
        baseline_end=date(2026, 11, 2),
    )
    assert second == first
    assert call_count == 0

    # Different tenant must miss tenant-a's cache entry and query OLAP for tenant-b.
    tenant_b = await engine.drilldown_pareto(
        tenant_id="tenant-b",
        metric_name="revenue",
        dimension="region",
        target_date=date(2026, 11, 3),
        baseline_start=date(2026, 11, 1),
        baseline_end=date(2026, 11, 2),
    )
    assert call_count == 1
    assert [c.dimension_value for c in tenant_b.contributors] == ["APAC"]
    assert tenant_b.contributors[0].current_value == pytest.approx(9999.0)


async def test_drilldown_pareto_rejects_invalid_dimension_and_dates() -> None:
    """Invalid dimensions raise ValueError without touching OLAP or cache."""
    repo = DuckDBOLAPRepository(db_path=":memory:")
    repo.ensure_schema()
    engine = KPIAnomalyEngine(olap_repo=repo, cache=InMemoryCache())

    with pytest.raises(ValueError, match="Unsupported dimension"):
        await engine.drilldown_pareto(
            tenant_id="tenant-a",
            metric_name="revenue",
            dimension="country; DROP TABLE kpi_fact_daily",
            target_date=date(2026, 11, 3),
            baseline_start=date(2026, 11, 1),
            baseline_end=date(2026, 11, 2),
        )

    with pytest.raises(ValueError, match="baseline_start"):
        await engine.drilldown_pareto(
            tenant_id="tenant-a",
            metric_name="revenue",
            dimension="region",
            target_date=date(2026, 11, 3),
            baseline_start=date(2026, 11, 5),
            baseline_end=date(2026, 11, 2),
        )


def test_detect_from_repository_end_to_end() -> None:
    """detect_from_repository queries DuckDB series and detects injected anomalies."""
    repo = DuckDBOLAPRepository(db_path=":memory:")
    repo.ensure_schema()
    series = _make_weekly_series(days=21, start=date(2026, 10, 1), inject={18: -900.0})
    repo.upsert_kpi_facts(
        [
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=obs_date,
                metric_name="gross_margin",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=obs_val,
            )
            for obs_date, obs_val in series
        ]
    )

    engine = KPIAnomalyEngine(olap_repo=repo)
    report = engine.detect_from_repository(
        tenant_id="tenant-a",
        metric_name="gross_margin",
        start_date=date(2026, 10, 1),
        end_date=date(2026, 10, 21),
        dimension_filters={"region": "NA"},
    )
    assert report.method == "holt_winters"
    assert len(report.points) == 21
    assert report.points[18].is_anomaly is True
    assert report.points[18].z_score < -2.5

    with pytest.raises(ValueError, match="Unsupported dimension"):
        engine.detect_from_repository(
            tenant_id="tenant-a",
            metric_name="gross_margin",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 21),
            dimension_filters={"invalid_dim": "x"},
        )

    with pytest.raises(ValueError, match="start_date"):
        engine.detect_from_repository(
            tenant_id="tenant-a",
            metric_name="gross_margin",
            start_date=date(2026, 10, 22),
            end_date=date(2026, 10, 21),
        )


async def test_bytes_cache_missing_repo_and_hw_failure_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify bytes cache decoding, missing repository guards, and HW fit fallback."""
    engine_no_repo = KPIAnomalyEngine()
    with pytest.raises(ValueError, match="olap_repo"):
        engine_no_repo.detect_from_repository(
            "tenant-a",
            "revenue",
            date(2026, 11, 1),
            date(2026, 11, 3),
        )
    with pytest.raises(ValueError, match="olap_repo"):
        await engine_no_repo.drilldown_pareto(
            "tenant-a",
            "revenue",
            "region",
            date(2026, 11, 3),
            date(2026, 11, 1),
            date(2026, 11, 2),
        )

    series = _make_weekly_series(days=20, inject={17: 900.0})
    with pytest.raises(ValueError, match="z_threshold"):
        engine_no_repo.detect_anomalies("tenant-a", "rev", series, z_threshold=-1.0)
    with pytest.raises(ValueError, match="seasonal_periods"):
        engine_no_repo.detect_anomalies("tenant-a", "rev", series, seasonal_periods=1)

    def _raise_fit(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("synthetic statsmodels failure")

    monkeypatch.setattr("app.engines.kpi_anomaly.ExponentialSmoothing", _raise_fit)
    fallback_report = engine_no_repo.detect_anomalies("tenant-a", "rev", series)
    assert fallback_report.method == "rolling_fallback"
    assert fallback_report.points[17].is_anomaly is True

    class BytesCache:
        def __init__(self) -> None:
            self.data: dict[str, bytes] = {}

        async def get(self, key: str) -> bytes | None:
            return self.data.get(key)

        async def set(self, key: str, value: str, ttl_seconds: int = 300) -> None:
            self.data[key] = value.encode("utf-8")

        async def delete(self, key: str) -> None:
            self.data.pop(key, None)

        async def get_json(self, key: str) -> Any | None:
            return None

        async def set_json(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
            pass

    repo = DuckDBOLAPRepository(db_path=":memory:")
    repo.ensure_schema()
    repo.upsert_kpi_facts(
        [
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 1),
                metric_name="revenue",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=100.0,
            ),
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=date(2026, 11, 2),
                metric_name="revenue",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=140.0,
            ),
        ]
    )
    bytes_cache = BytesCache()
    cached_engine = KPIAnomalyEngine(olap_repo=repo, cache=bytes_cache)
    first = await cached_engine.drilldown_pareto(
        "tenant-a",
        "revenue",
        "region",
        date(2026, 11, 2),
        date(2026, 11, 1),
        date(2026, 11, 1),
    )
    second = await cached_engine.drilldown_pareto(
        "tenant-a",
        "revenue",
        "region",
        date(2026, 11, 2),
        date(2026, 11, 1),
        date(2026, 11, 1),
    )
    assert second == first
    assert len(bytes_cache.data) == 1


def test_small_sample_mad_duplicate_dates_and_warmup_window() -> None:
    """Small-sample MAD detects spikes, duplicate dates aggregate, and warmup_days fits HW."""
    engine = KPIAnomalyEngine(z_threshold=2.5, seasonal_periods=7)

    # Small sample (n=4) with one strong spike must still exceed z_threshold via MAD scaling.
    small_spike = [
        (date(2026, 11, 1), 100.0),
        (date(2026, 11, 2), 100.0),
        (date(2026, 11, 3), 100.0),
        (date(2026, 11, 4), 500.0),
    ]
    spike_report = engine.detect_anomalies("tenant-a", "revenue", small_spike)
    assert spike_report.method == "rolling_fallback"
    assert spike_report.points[-1].is_anomaly is True
    assert spike_report.points[-1].z_score > 2.5

    small_flat = [(date(2026, 11, 1) + timedelta(days=i), 100.0) for i in range(4)]
    flat_report = engine.detect_anomalies("tenant-a", "revenue", small_flat)
    assert flat_report.anomalies == []
    assert all(pt.z_score == 0.0 for pt in flat_report.points)

    # Duplicate dates sum additive metrics and average ratio metrics.
    dup_rev = engine.detect_anomalies(
        "tenant-a",
        "revenue",
        [(date(2026, 11, 1), 100.0), (date(2026, 11, 1), 150.0)],
    )
    assert len(dup_rev.points) == 1
    assert dup_rev.points[0].actual == 250.0

    dup_margin = engine.detect_anomalies(
        "tenant-a",
        "gross_margin_pct",
        [(date(2026, 11, 1), 60.0), (date(2026, 11, 1), 80.0)],
    )
    assert len(dup_margin.points) == 1
    assert dup_margin.points[0].actual == 70.0

    # Warmup window loads 14 prior days for Holt-Winters while returning only [start..end].
    repo = DuckDBOLAPRepository(db_path=":memory:")
    repo.ensure_schema()
    full_series = _make_weekly_series(days=21, start=date(2026, 10, 1), inject={19: 950.0})
    repo.upsert_kpi_facts(
        [
            KPIFactRecord(
                tenant_id="tenant-a",
                metric_date=obs_date,
                metric_name="revenue",
                region="NA",
                channel="direct",
                segment="enterprise",
                plan_tier="scale",
                metric_value=obs_val,
            )
            for obs_date, obs_val in full_series
        ]
    )
    warmed_engine = KPIAnomalyEngine(olap_repo=repo)
    window_report = warmed_engine.detect_from_repository(
        tenant_id="tenant-a",
        metric_name="revenue",
        start_date=date(2026, 10, 15),
        end_date=date(2026, 10, 21),
        warmup_days=14,
    )
    assert window_report.method == "holt_winters"
    assert len(window_report.points) == 7
    assert window_report.points[0].metric_date == date(2026, 10, 15)
    assert any(
        pt.metric_date == date(2026, 10, 20) and pt.is_anomaly for pt in window_report.points
    )
    repo.close()
