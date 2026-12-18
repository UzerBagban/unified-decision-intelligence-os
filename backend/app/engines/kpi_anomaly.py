"""KPI Anomaly Detection Engine and dimensional Pareto drill-down service."""

from __future__ import annotations

import asyncio
import warnings
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Literal, Protocol, runtime_checkable
from urllib.parse import quote

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field
from statsmodels.tsa.holtwinters import ExponentialSmoothing  # type: ignore[import-untyped]

from app.repositories.olap import _is_ratio_metric

ALLOWED_DIMENSIONS: frozenset[str] = frozenset({"region", "channel", "segment", "plan_tier"})

SeverityLevel = Literal["normal", "warning", "critical"]
DetectionMethod = Literal["holt_winters", "rolling_fallback"]

_DEFAULT_Z_THRESHOLD = 2.5
_DEFAULT_SEASONAL_PERIODS = 7
_DEFAULT_CACHE_TTL_SECONDS = 300
_MIN_HOLT_WINTERS_POINTS = 14
_EPSILON = 1e-12


def validate_dimension(dimension: str) -> str:
    """Validate a drill-down dimension against the allowlisted OLAP dimensions."""
    if dimension not in ALLOWED_DIMENSIONS:
        allowed = ", ".join(sorted(ALLOWED_DIMENSIONS))
        raise ValueError(f"Unsupported dimension {dimension!r}; allowed dimensions: {allowed}")
    return dimension


def _validate_non_empty(value: str, field_name: str) -> str:
    """Ensure a required string identifier is non-empty after stripping."""
    if not value or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


@runtime_checkable
class KPISeriesPointProtocol(Protocol):
    """Structural protocol matching daily KPI series points from OLAP repositories."""

    @property
    def metric_date(self) -> date:
        """Observation date."""
        ...

    @property
    def value(self) -> float:
        """Observed metric value."""
        ...


@runtime_checkable
class ParetoContributorProtocol(Protocol):
    """Structural protocol matching dimensional Pareto rows from OLAP repositories."""

    @property
    def dimension(self) -> str:
        """Dimension name."""
        ...

    @property
    def dimension_value(self) -> str:
        """Dimension slice value."""
        ...

    @property
    def current_value(self) -> float:
        """Observed value on target date."""
        ...

    @property
    def baseline_value(self) -> float:
        """Mean value across the baseline window."""
        ...

    @property
    def delta(self) -> float:
        """Signed difference (current_value - baseline_value)."""
        ...

    @property
    def delta_pct(self) -> float:
        """Percentage change relative to baseline."""
        ...

    @property
    def contribution_pct(self) -> float:
        """Share of total absolute delta."""
        ...

    @property
    def cumulative_pct(self) -> float:
        """Cumulative Pareto share of absolute delta."""
        ...


@runtime_checkable
class OLAPRepositoryProtocol(Protocol):
    """Structural protocol for analytical repositories used by KPIAnomalyEngine."""

    def get_kpi_series(
        self,
        tenant_id: str,
        metric_name: str,
        start_date: date,
        end_date: date,
        dimension_filters: dict[str, str] | None = None,
    ) -> Sequence[KPISeriesPointProtocol]:
        """Return ordered daily KPI observations for a tenant and metric."""
        ...

    def get_dimensional_pareto(
        self,
        tenant_id: str,
        metric_name: str,
        dimension: str,
        target_date: date,
        baseline_start: date,
        baseline_end: date,
    ) -> Sequence[ParetoContributorProtocol]:
        """Return dimensional Pareto contributors for a target date vs. baseline window."""
        ...


@runtime_checkable
class CacheBackendProtocol(Protocol):
    """Structural protocol for optional asynchronous key-value cache backends."""

    async def get(self, key: str) -> str | bytes | None:
        """Retrieve a cached payload by key, or None on miss."""
        ...

    async def set(
        self, key: str, value: str, ttl_seconds: int = _DEFAULT_CACHE_TTL_SECONDS
    ) -> None:
        """Store a serialized payload under key with a TTL in seconds."""
        ...

    async def delete(self, key: str) -> None:
        """Delete a cached payload by key."""
        ...


class KPIObservation(BaseModel):
    """Single KPI observation input for anomaly detection."""

    model_config = ConfigDict(frozen=True)

    metric_date: date
    value: float


class AnomalyPoint(BaseModel):
    """Single evaluated time-series point with baseline corridor and anomaly status."""

    model_config = ConfigDict(frozen=True)

    metric_date: date
    actual: float
    baseline: float
    lower_bound: float
    upper_bound: float
    residual: float
    z_score: float
    is_anomaly: bool
    severity: SeverityLevel


class KPIAnomalyReport(BaseModel):
    """Complete KPI anomaly scan output for a tenant metric series."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    metric_name: str
    z_threshold: float = Field(gt=0.0)
    method: DetectionMethod
    points: list[AnomalyPoint]
    anomalies: list[AnomalyPoint]


class ParetoContributor(BaseModel):
    """Ranked dimensional slice explaining deviation on a target date."""

    model_config = ConfigDict(frozen=True)

    dimension: str
    dimension_value: str
    current_value: float
    baseline_value: float
    delta: float
    delta_pct: float
    contribution_pct: float
    cumulative_pct: float


class DimensionalDrilldownResult(BaseModel):
    """Pareto-ranked dimensional drill-down result for an anomalous KPI date."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    metric_name: str
    dimension: str
    target_date: date
    contributors: list[ParetoContributor]


def _pareto_cache_key(
    tenant_id: str,
    metric_name: str,
    dimension: str,
    target_date: date,
    baseline_start: date,
    baseline_end: date,
) -> str:
    """Build a collision-free, tenant-scoped cache key for Pareto drill-down payloads."""
    safe_tenant = quote(tenant_id, safe="")
    safe_metric = quote(metric_name, safe="")
    return (
        f"kpi:pareto:{safe_tenant}:{safe_metric}:{dimension}:"
        f"{target_date.isoformat()}:{baseline_start.isoformat()}:{baseline_end.isoformat()}"
    )


def _classify_severity(abs_z: float, z_threshold: float) -> SeverityLevel:
    """Classify anomaly severity from |Z| relative to configured threshold."""
    critical_threshold = z_threshold + 1.0
    if abs_z >= critical_threshold:
        return "critical"
    if abs_z > z_threshold:
        return "warning"
    return "normal"


def _fit_holt_winters(
    values: NDArray[np.float64],
    seasonal_periods: int,
    seasonal: Literal["add", "mul"],
) -> NDArray[np.float64] | None:
    """Fit Holt-Winters seasonal model and return fitted baseline values, or None on failure."""
    effective_seasonal: Literal["add", "mul"] = seasonal
    if effective_seasonal == "mul" and bool(np.any(values <= 0.0)):
        effective_seasonal = "add"

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            model = ExponentialSmoothing(
                values,
                trend="add",
                seasonal=effective_seasonal,
                seasonal_periods=seasonal_periods,
                initialization_method="estimated",
            )
            fit = model.fit(optimized=True)
            fitted = np.asarray(fit.fittedvalues, dtype=np.float64)
    except Exception:
        return None

    if fitted.shape != values.shape or not bool(np.all(np.isfinite(fitted))):
        return None
    return fitted


def _fit_rolling_fallback(values: NDArray[np.float64], window: int) -> NDArray[np.float64]:
    """Compute a deterministic causal rolling-mean baseline for short or flat series."""
    count = len(values)
    baseline = np.empty(count, dtype=np.float64)
    if count == 0:
        return baseline

    baseline[0] = values[0]
    effective_window = max(1, window)
    for idx in range(1, count):
        start_idx = max(0, idx - effective_window)
        baseline[idx] = float(np.mean(values[start_idx:idx]))
    return baseline


def _build_anomaly_points(
    dates: Sequence[date],
    values: NDArray[np.float64],
    baseline: NDArray[np.float64],
    z_threshold: float,
) -> list[AnomalyPoint]:
    """Compute residuals, Z-scores, confidence corridors, and severity labels."""
    residuals = values - baseline
    if len(residuals) <= 1:
        residual_std = 0.0
    elif len(residuals) <= 6:
        median_res = float(np.median(residuals))
        abs_dev = np.abs(residuals - median_res)
        mad = float(np.median(abs_dev))
        if mad > _EPSILON:
            residual_std = 1.4826 * mad
        else:
            noise_floor = max(_EPSILON, 1e-4 * max(1.0, float(np.median(np.abs(values)))))
            if float(np.max(abs_dev)) > noise_floor:
                # Guard against zero-MAD masking when most points sit near the baseline.
                residual_std = float(np.std(residuals, ddof=1)) * 0.25
            else:
                residual_std = 0.0
    else:
        residual_std = float(np.std(residuals, ddof=1))

    has_variance = np.isfinite(residual_std) and residual_std > _EPSILON
    points: list[AnomalyPoint] = []
    for idx, metric_date in enumerate(dates):
        actual = float(values[idx])
        base = float(baseline[idx])
        residual = float(residuals[idx])
        if has_variance:
            z_score = residual / residual_std
            margin = z_threshold * residual_std
            lower_bound = base - margin
            upper_bound = base + margin
            severity = _classify_severity(abs(z_score), z_threshold)
            is_anomaly = severity != "normal"
        else:
            z_score = 0.0
            lower_bound = base
            upper_bound = base
            severity = "normal"
            is_anomaly = False

        points.append(
            AnomalyPoint(
                metric_date=metric_date,
                actual=actual,
                baseline=base,
                lower_bound=lower_bound,
                upper_bound=upper_bound,
                residual=residual,
                z_score=z_score,
                is_anomaly=is_anomaly,
                severity=severity,
            )
        )
    return points


def _normalize_pareto_contributors(
    dimension: str,
    raw_contributors: Sequence[ParetoContributorProtocol],
) -> list[ParetoContributor]:
    """Sort contributors by descending |delta| and recompute Pareto cumulative share."""
    sorted_raw = sorted(
        raw_contributors,
        key=lambda item: (-abs(float(item.delta)), str(item.dimension_value)),
    )
    total_abs_delta = sum(abs(float(item.delta)) for item in sorted_raw)

    normalized: list[ParetoContributor] = []
    running_pct = 0.0
    for item in sorted_raw:
        current_val = float(item.current_value)
        baseline_val = float(item.baseline_value)
        delta = float(item.delta)
        delta_pct = (delta / abs(baseline_val) * 100.0) if abs(baseline_val) > _EPSILON else 0.0
        contribution_pct = (
            (abs(delta) / total_abs_delta * 100.0) if total_abs_delta > _EPSILON else 0.0
        )
        running_pct = min(100.0, running_pct + contribution_pct)
        normalized.append(
            ParetoContributor(
                dimension=dimension,
                dimension_value=str(item.dimension_value),
                current_value=current_val,
                baseline_value=baseline_val,
                delta=delta,
                delta_pct=delta_pct,
                contribution_pct=contribution_pct,
                cumulative_pct=running_pct,
            )
        )
    return normalized


class KPIAnomalyEngine:
    """Seasonal KPI anomaly detector and cached dimensional Pareto drill-down engine."""

    def __init__(
        self,
        olap_repo: OLAPRepositoryProtocol | None = None,
        cache: CacheBackendProtocol | None = None,
        *,
        z_threshold: float = _DEFAULT_Z_THRESHOLD,
        seasonal_periods: int = _DEFAULT_SEASONAL_PERIODS,
        seasonal: Literal["add", "mul"] = "add",
        cache_ttl_seconds: int = _DEFAULT_CACHE_TTL_SECONDS,
    ) -> None:
        if z_threshold <= 0.0:
            raise ValueError("z_threshold must be positive")
        if seasonal_periods < 2:
            raise ValueError("seasonal_periods must be at least 2")
        if cache_ttl_seconds <= 0:
            raise ValueError("cache_ttl_seconds must be positive")

        self._olap_repo = olap_repo
        self._cache = cache
        self._z_threshold = float(z_threshold)
        self._seasonal_periods = seasonal_periods
        self._seasonal: Literal["add", "mul"] = seasonal
        self._cache_ttl_seconds = cache_ttl_seconds

    def detect_anomalies(
        self,
        tenant_id: str,
        metric_name: str,
        series: Sequence[KPISeriesPointProtocol | tuple[date, float]],
        *,
        z_threshold: float | None = None,
        seasonal_periods: int | None = None,
    ) -> KPIAnomalyReport:
        """Score a daily KPI series using Holt-Winters with deterministic rolling fallback."""
        validated_tenant = _validate_non_empty(tenant_id, "tenant_id")
        validated_metric = _validate_non_empty(metric_name, "metric_name")
        effective_z = self._z_threshold if z_threshold is None else float(z_threshold)
        if effective_z <= 0.0:
            raise ValueError("z_threshold must be positive")

        effective_periods = self._seasonal_periods if seasonal_periods is None else seasonal_periods
        if effective_periods < 2:
            raise ValueError("seasonal_periods must be at least 2")

        if not series:
            return KPIAnomalyReport(
                tenant_id=validated_tenant,
                metric_name=validated_metric,
                z_threshold=effective_z,
                method="rolling_fallback",
                points=[],
                anomalies=[],
            )

        aggregated: dict[date, list[float]] = {}
        for item in series:
            if isinstance(item, tuple):
                obs_date, obs_val = item
            else:
                obs_date, obs_val = item.metric_date, item.value
            val = float(obs_val)
            if not np.isfinite(val):
                raise ValueError(f"Non-finite metric value encountered on {obs_date.isoformat()}")
            aggregated.setdefault(obs_date, []).append(val)

        use_mean = _is_ratio_metric(validated_metric)
        parsed = sorted(
            (
                obs_date,
                (sum(vals) / len(vals)) if use_mean else sum(vals),
            )
            for obs_date, vals in aggregated.items()
        )
        dates = [pair[0] for pair in parsed]
        values = np.asarray([pair[1] for pair in parsed], dtype=np.float64)

        min_hw_points = max(_MIN_HOLT_WINTERS_POINTS, 2 * effective_periods)
        has_signal_variance = len(values) > 1 and float(np.ptp(values)) > _EPSILON

        method: DetectionMethod = "rolling_fallback"
        baseline: NDArray[np.float64] | None = None

        if len(values) >= min_hw_points and has_signal_variance:
            baseline = _fit_holt_winters(values, effective_periods, self._seasonal)
            if baseline is not None:
                method = "holt_winters"

        if baseline is None:
            baseline = _fit_rolling_fallback(values, effective_periods)
            method = "rolling_fallback"

        points = _build_anomaly_points(dates, values, baseline, effective_z)
        anomalies = [point for point in points if point.is_anomaly]

        return KPIAnomalyReport(
            tenant_id=validated_tenant,
            metric_name=validated_metric,
            z_threshold=effective_z,
            method=method,
            points=points,
            anomalies=anomalies,
        )

    def detect_from_repository(
        self,
        tenant_id: str,
        metric_name: str,
        start_date: date,
        end_date: date,
        *,
        dimension_filters: dict[str, str] | None = None,
        z_threshold: float | None = None,
        warmup_days: int = 14,
        olap_repo: OLAPRepositoryProtocol | None = None,
    ) -> KPIAnomalyReport:
        """Query daily KPI observations from the OLAP repository and run anomaly detection."""
        validated_tenant = _validate_non_empty(tenant_id, "tenant_id")
        validated_metric = _validate_non_empty(metric_name, "metric_name")
        if start_date > end_date:
            raise ValueError("start_date must be on or before end_date")
        if warmup_days < 0:
            raise ValueError("warmup_days must be non-negative")
        if dimension_filters:
            for dim_key in dimension_filters:
                validate_dimension(dim_key)

        repo = olap_repo if olap_repo is not None else self._olap_repo
        if repo is None:
            raise ValueError("olap_repo must be configured to query KPI series")

        query_start = start_date - timedelta(days=warmup_days) if warmup_days > 0 else start_date
        series = repo.get_kpi_series(
            tenant_id=validated_tenant,
            metric_name=validated_metric,
            start_date=query_start,
            end_date=end_date,
            dimension_filters=dimension_filters,
        )
        full_report = self.detect_anomalies(
            tenant_id=validated_tenant,
            metric_name=validated_metric,
            series=series,
            z_threshold=z_threshold,
        )
        if warmup_days == 0:
            return full_report

        window_points = [pt for pt in full_report.points if pt.metric_date >= start_date]
        window_anomalies = [pt for pt in window_points if pt.is_anomaly]
        return KPIAnomalyReport(
            tenant_id=full_report.tenant_id,
            metric_name=full_report.metric_name,
            z_threshold=full_report.z_threshold,
            method=full_report.method,
            points=window_points,
            anomalies=window_anomalies,
        )

    async def drilldown_pareto(
        self,
        tenant_id: str,
        metric_name: str,
        dimension: str,
        target_date: date,
        baseline_start: date,
        baseline_end: date,
        *,
        olap_repo: OLAPRepositoryProtocol | None = None,
    ) -> DimensionalDrilldownResult:
        """Run allowlisted dimensional Pareto drill-down with tenant-scoped caching."""
        validated_tenant = _validate_non_empty(tenant_id, "tenant_id")
        validated_metric = _validate_non_empty(metric_name, "metric_name")
        canonical_dim = validate_dimension(dimension)
        if baseline_start > baseline_end:
            raise ValueError("baseline_start must be on or before baseline_end")

        cache_key = _pareto_cache_key(
            validated_tenant,
            validated_metric,
            canonical_dim,
            target_date,
            baseline_start,
            baseline_end,
        )
        if self._cache is not None:
            cached_payload = await self._cache.get(cache_key)
            if cached_payload is not None:
                if isinstance(cached_payload, bytes):
                    return DimensionalDrilldownResult.model_validate_json(
                        cached_payload.decode("utf-8")
                    )
                return DimensionalDrilldownResult.model_validate_json(cached_payload)

        repo = olap_repo if olap_repo is not None else self._olap_repo
        if repo is None:
            raise ValueError("olap_repo must be configured for dimensional drill-down")

        raw_contributors = await asyncio.to_thread(
            repo.get_dimensional_pareto,
            tenant_id=validated_tenant,
            metric_name=validated_metric,
            dimension=canonical_dim,
            target_date=target_date,
            baseline_start=baseline_start,
            baseline_end=baseline_end,
        )
        contributors = _normalize_pareto_contributors(canonical_dim, raw_contributors)
        result = DimensionalDrilldownResult(
            tenant_id=validated_tenant,
            metric_name=validated_metric,
            dimension=canonical_dim,
            target_date=target_date,
            contributors=contributors,
        )
        if self._cache is not None:
            await self._cache.set(
                cache_key,
                result.model_dump_json(),
                ttl_seconds=self._cache_ttl_seconds,
            )
        return result


__all__ = [
    "ALLOWED_DIMENSIONS",
    "AnomalyPoint",
    "CacheBackendProtocol",
    "DetectionMethod",
    "DimensionalDrilldownResult",
    "KPIAnomalyEngine",
    "KPIAnomalyReport",
    "KPIObservation",
    "KPISeriesPointProtocol",
    "OLAPRepositoryProtocol",
    "ParetoContributor",
    "ParetoContributorProtocol",
    "SeverityLevel",
    "validate_dimension",
]
