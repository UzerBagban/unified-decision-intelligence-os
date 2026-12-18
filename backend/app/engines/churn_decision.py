"""Churn Decision Engine: versioned scoring, ESV ranking, TreeSHAP, and locked recourse."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from itertools import combinations, product
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import joblib  # type: ignore[import-untyped]
import numpy as np
import shap  # type: ignore[import-untyped]
import xgboost as xgb
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sklearn.ensemble import (  # type: ignore[import-untyped]
    GradientBoostingClassifier,
    RandomForestClassifier,
)
from sklearn.metrics import (  # type: ignore[import-untyped]
    accuracy_score,
    brier_score_loss,
    roc_auc_score,
)

LOCKED_FIRMOGRAPHIC_FEATURES: tuple[str, ...] = (
    "industry",
    "company_size",
    "region",
    "tenure_months",
)

ACTIONABLE_LEVER_FEATURES: tuple[str, ...] = (
    "support_response_hrs",
    "onboarding_completion_pct",
    "seat_utilization_pct",
    "discount_pct",
)

ALL_CHURN_FEATURES: tuple[str, ...] = LOCKED_FIRMOGRAPHIC_FEATURES + ACTIONABLE_LEVER_FEATURES

CATEGORICAL_FIRMOGRAPHIC_FEATURES: tuple[str, ...] = ("industry", "company_size", "region")

DEFAULT_CATEGORY_MAPPINGS: dict[str, dict[str, int]] = {
    "industry": {
        "saas": 0,
        "fintech": 1,
        "healthcare": 2,
        "retail": 3,
        "manufacturing": 4,
    },
    "company_size": {
        "smb": 0,
        "mid_market": 1,
        "enterprise": 2,
    },
    "region": {
        "na": 0,
        "emea": 1,
        "apac": 2,
        "latam": 3,
    },
}

ACTIONABLE_LEVER_BOUNDS: dict[str, tuple[float, float]] = {
    "support_response_hrs": (1.0, 72.0),
    "onboarding_completion_pct": (0.0, 100.0),
    "seat_utilization_pct": (0.0, 100.0),
    "discount_pct": (0.0, 35.0),
}

SaveabilityDirection = Literal["higher_is_headroom", "lower_is_headroom"]

_SAVEABILITY_WEIGHTS: dict[str, tuple[float, SaveabilityDirection]] = {
    "support_response_hrs": (0.30, "higher_is_headroom"),
    "onboarding_completion_pct": (0.30, "lower_is_headroom"),
    "seat_utilization_pct": (0.25, "lower_is_headroom"),
    "discount_pct": (0.15, "lower_is_headroom"),
}

_SIZE_SAVEABILITY_MULTIPLIER: dict[str, float] = {
    "enterprise": 1.05,
    "mid_market": 1.00,
    "smb": 0.90,
}

_LEVER_LABELS: dict[str, tuple[str, str]] = {
    "support_response_hrs": ("support response SLA", "hrs"),
    "onboarding_completion_pct": ("onboarding completion", "%"),
    "seat_utilization_pct": ("seat utilization", "%"),
    "discount_pct": ("retention discount", "%"),
}

_DEFAULT_SHAP_CACHE_TTL_SECONDS = 3600
_SHAP_ZERO_TOLERANCE = 1e-9
_SPARSITY_PENALTY = 0.05

ModelType = Literal["xgboost", "gradient_boosting", "random_forest"]


class ChurnEngineError(Exception):
    """Base error for the Churn Decision Engine."""


class ModelArtifactNotFoundError(ChurnEngineError, FileNotFoundError):
    """Raised when a requested model version or artifact file is missing."""


class ModelChecksumMismatchError(ChurnEngineError, ValueError):
    """Raised when the SHA-256 digest of a .joblib artifact fails verification."""


class InvalidFeatureInputError(ChurnEngineError, ValueError):
    """Raised when account identifiers, bounds, or categorical values are invalid."""


class LockedFeatureMutationError(ChurnEngineError, RuntimeError):
    """Raised if a counterfactual candidate alters any locked firmographic feature."""


@runtime_checkable
class CacheBackend(Protocol):
    """Structural cache interface compatible with InMemoryCache and Redis backends."""

    def get(self, key: str) -> Any:
        """Fetch a cached value by key, returning None on a cache miss."""
        ...

    def set(self, key: str, value: Any) -> Any:
        """Store a value under ``key``."""
        ...


class InMemoryCache:
    """Thread-safe in-memory TTL cache implementing ``CacheBackend``."""

    def __init__(self, default_ttl_seconds: int = _DEFAULT_SHAP_CACHE_TTL_SECONDS) -> None:
        if default_ttl_seconds <= 0:
            raise ValueError("default_ttl_seconds must be positive")
        self._default_ttl_seconds = default_ttl_seconds
        self._store: dict[str, tuple[float | None, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        """Return the cached value for ``key`` if present and unexpired."""
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at is not None and now >= expires_at:
                del self._store[key]
                return None
            return value

    def set(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        """Cache ``value`` under ``key`` with an optional TTL in seconds."""
        effective_ttl = self._default_ttl_seconds if ttl_seconds is None else ttl_seconds
        expires_at = time.monotonic() + effective_ttl if effective_ttl > 0 else None
        with self._lock:
            self._store[key] = (expires_at, value)

    def delete(self, key: str) -> bool:
        """Remove ``key`` from the cache, returning True if it existed."""
        with self._lock:
            return self._store.pop(key, None) is not None

    def clear(self) -> None:
        """Remove all entries from the cache."""
        with self._lock:
            self._store.clear()


class ChurnFeatureVector(BaseModel):
    """Validated firmographic and actionable-lever feature vector for a B2B account."""

    model_config = ConfigDict(frozen=True)

    industry: str = Field(min_length=1)
    company_size: str = Field(min_length=1)
    region: str = Field(min_length=1)
    tenure_months: float = Field(ge=0.0)
    support_response_hrs: float = Field(ge=0.0)
    onboarding_completion_pct: float = Field(ge=0.0, le=100.0)
    seat_utilization_pct: float = Field(ge=0.0, le=100.0)
    discount_pct: float = Field(ge=0.0, le=100.0)

    @field_validator(
        "tenure_months",
        "support_response_hrs",
        "onboarding_completion_pct",
        "seat_utilization_pct",
        "discount_pct",
    )
    @classmethod
    def _validate_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Feature value must be finite")
        return float(value)

    @field_validator("industry", "company_size", "region")
    @classmethod
    def _normalize_category(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not normalized:
            raise ValueError("Categorical feature value must not be blank")
        return normalized

    def locked_dict(self) -> dict[str, str | float]:
        """Return only the locked firmographic feature values."""
        return {name: getattr(self, name) for name in LOCKED_FIRMOGRAPHIC_FEATURES}

    def actionable_dict(self) -> dict[str, float]:
        """Return only the actionable lever values."""
        return {name: float(getattr(self, name)) for name in ACTIONABLE_LEVER_FEATURES}


class ChurnAccountInput(BaseModel):
    """Account record scored and ranked by the Churn Decision Engine."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    account_name: str = ""
    arr: float = Field(ge=0.0)
    features: ChurnFeatureVector
    saveability: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("tenant_id", "account_id")
    @classmethod
    def _validate_non_blank_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Identifier must not be blank")
        return stripped

    @field_validator("arr")
    @classmethod
    def _validate_arr(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("arr must be finite")
        return float(value)


class ChurnModelMetadata(BaseModel):
    """Metadata stored alongside each versioned ``model.joblib`` artifact."""

    model_config = ConfigDict(frozen=True)

    model_version: str = Field(min_length=1)
    model_type: str = Field(min_length=1)
    sha256: str = Field(min_length=64, max_length=64)
    feature_names: tuple[str, ...]
    locked_features: tuple[str, ...] = LOCKED_FIRMOGRAPHIC_FEATURES
    actionable_features: tuple[str, ...] = ACTIONABLE_LEVER_FEATURES
    category_mappings: dict[str, dict[str, int]]
    trained_at: datetime
    metrics: dict[str, float] = Field(default_factory=dict)


class ChurnQueueItem(BaseModel):
    """Prioritized account entry in the CSM churn save queue."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    account_id: str
    account_name: str
    arr: float
    churn_probability: float
    saveability: float
    expected_save_value: float
    model_version: str
    features: ChurnFeatureVector


class FeatureAttribution(BaseModel):
    """Single-feature TreeSHAP contribution for an account."""

    model_config = ConfigDict(frozen=True)

    feature: str
    value: str | float
    shap_value: float
    direction: Literal["increases_risk", "decreases_risk", "neutral"]
    is_actionable: bool


class ChurnExplanation(BaseModel):
    """Cached or freshly computed TreeSHAP explanation for an account."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    account_id: str
    model_version: str
    base_value: float
    churn_probability: float
    attributions: list[FeatureAttribution]
    top_positive_drivers: list[FeatureAttribution]
    top_negative_drivers: list[FeatureAttribution]
    cache_hit: bool = False


class RecourseAction(BaseModel):
    """Single actionable lever change recommended by counterfactual recourse."""

    model_config = ConfigDict(frozen=True)

    feature: str
    current_value: float
    recommended_value: float
    delta: float
    normalized_effort: float
    action_summary: str


class CounterfactualRecourse(BaseModel):
    """Counterfactual save plan preserving all locked firmographic features."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    account_id: str
    model_version: str
    original_prob: float
    projected_prob: float
    target_prob: float
    target_reached: bool
    expected_save_value_gain: float
    total_effort: float
    recommended_actions: list[RecourseAction]
    original_features: ChurnFeatureVector
    counterfactual_features: ChurnFeatureVector
    locked_features_preserved: bool = True


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _validate_version_segment(version: str) -> str:
    stripped = version.strip()
    if (
        not stripped
        or "/" in stripped
        or "\\" in stripped
        or ".." in stripped
        or stripped in {".", ".."}
    ):
        raise InvalidFeatureInputError(f"Invalid model version identifier: {version!r}")
    return stripped


def _compute_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_shap_cache_key(
    tenant_id: str,
    account_id: str,
    model_version: str,
    features: ChurnFeatureVector | None = None,
) -> str:
    """Build the deterministic cache key scoped by tenant, account, model version, and features."""
    t_id = tenant_id.strip()
    a_id = account_id.strip()
    m_ver = _validate_version_segment(model_version)
    if not t_id or not a_id:
        raise InvalidFeatureInputError("tenant_id and account_id must be non-empty")
    if features is None:
        return f"churn:shap:{t_id}:{a_id}:{m_ver}"
    feature_digest = hashlib.sha256(features.model_dump_json().encode("utf-8")).hexdigest()[:12]
    return f"churn:shap:{t_id}:{a_id}:{m_ver}:{feature_digest}"


_SEGMENT_TO_COMPANY_SIZE: dict[str, str] = {
    "enterprise": "enterprise",
    "mid_market": "mid_market",
    "midmarket": "mid_market",
    "smb": "smb",
    "startup": "smb",
}
_REGION_ALIASES: dict[str, str] = {
    "na": "na",
    "north_america": "na",
    "emea": "emea",
    "apac": "apac",
    "latam": "latam",
}


def snapshot_to_churn_input(
    snapshot: Any,
    *,
    category_mappings: Mapping[str, Mapping[str, int]] | None = None,
) -> ChurnAccountInput:
    """Convert an OLAP ``AccountSnapshot`` into a validated ``ChurnAccountInput`` consistently."""
    mappings = category_mappings or DEFAULT_CATEGORY_MAPPINGS
    industry_map = mappings.get("industry", DEFAULT_CATEGORY_MAPPINGS["industry"])
    size_map = mappings.get("company_size", DEFAULT_CATEGORY_MAPPINGS["company_size"])
    region_map = mappings.get("region", DEFAULT_CATEGORY_MAPPINGS["region"])

    industry = "saas" if "saas" in industry_map else next(iter(industry_map))

    raw_segment = str(snapshot.segment).strip().lower()
    company_size = _SEGMENT_TO_COMPANY_SIZE.get(raw_segment, raw_segment)
    if company_size not in size_map:
        company_size = "mid_market" if "mid_market" in size_map else next(iter(size_map))

    raw_region = str(snapshot.region).strip().lower()
    region = _REGION_ALIASES.get(raw_region, raw_region)
    if region not in region_map:
        region = "na" if "na" in region_map else next(iter(region_map))

    usage_pct = round(max(0.0, min(100.0, float(snapshot.usage_score))), 2)
    support_hrs = round(max(1.0, min(72.0, 72.0 - usage_pct * 0.65)), 2)
    onboarding_pct = round(max(0.0, min(100.0, usage_pct * 0.95)), 2)
    discount_pct = round(max(0.0, min(100.0, float(snapshot.discount_pct))), 2)

    features = ChurnFeatureVector(
        industry=industry,
        company_size=company_size,
        region=region,
        tenure_months=float(max(0, int(snapshot.tenure_months))),
        support_response_hrs=support_hrs,
        onboarding_completion_pct=onboarding_pct,
        seat_utilization_pct=usage_pct,
        discount_pct=discount_pct,
    )
    return ChurnAccountInput(
        tenant_id=str(snapshot.tenant_id),
        account_id=str(snapshot.account_id),
        account_name=str(snapshot.account_name),
        arr=float(snapshot.arr),
        features=features,
        saveability=float(snapshot.saveability),
    )


def estimate_saveability(features: ChurnFeatureVector) -> float:
    """Compute transparent saveability in ``[0.0, 1.0]`` from actionable lever headroom."""
    headroom_score = 0.0
    for feature_name, (weight, direction) in _SAVEABILITY_WEIGHTS.items():
        low, high = ACTIONABLE_LEVER_BOUNDS[feature_name]
        span = high - low
        clamped_val = _clamp(float(getattr(features, feature_name)), low, high)
        if direction == "higher_is_headroom":
            normalized = (clamped_val - low) / span
        else:
            normalized = (high - clamped_val) / span
        headroom_score += weight * normalized

    multiplier = _SIZE_SAVEABILITY_MULTIPLIER.get(features.company_size.lower(), 1.0)
    return _clamp(round(headroom_score * multiplier, 6), 0.0, 1.0)


def compute_expected_save_value(
    arr: float,
    churn_probability: float,
    saveability: float,
) -> float:
    """Compute ``ARR * churn_probability * saveability`` with bounds clamping."""
    if not math.isfinite(arr) or arr < 0.0:
        raise InvalidFeatureInputError(f"arr must be finite and >= 0, got {arr!r}")
    if not math.isfinite(churn_probability):
        raise InvalidFeatureInputError("churn_probability must be finite")
    if not math.isfinite(saveability):
        raise InvalidFeatureInputError("saveability must be finite")
    prob = _clamp(float(churn_probability), 0.0, 1.0)
    save = _clamp(float(saveability), 0.0, 1.0)
    return float(arr) * prob * save


@dataclass(slots=True)
class ChurnModelArtifact:
    """Verified tree model artifact loaded from the model registry."""

    model: Any
    metadata: ChurnModelMetadata
    artifact_path: Path
    metadata_path: Path
    _explainer: Any = dataclass_field(default=None, init=False, repr=False)
    _explainer_lock: threading.Lock = dataclass_field(
        default_factory=threading.Lock,
        init=False,
        repr=False,
    )

    def encode_features(self, features: ChurnFeatureVector) -> NDArray[np.float64]:
        """Encode a single ``ChurnFeatureVector`` into a ``(1, 8)`` float64 array."""
        return self.encode_batch([features])

    def encode_batch(self, feature_rows: Sequence[ChurnFeatureVector]) -> NDArray[np.float64]:
        """Encode multiple ``ChurnFeatureVector`` objects in ``ALL_CHURN_FEATURES`` order."""
        if not feature_rows:
            return np.empty((0, len(self.metadata.feature_names)), dtype=np.float64)
        matrix = np.zeros((len(feature_rows), len(self.metadata.feature_names)), dtype=np.float64)
        for row_idx, feat in enumerate(feature_rows):
            for col_idx, col_name in enumerate(self.metadata.feature_names):
                raw_val = getattr(feat, col_name)
                if col_name in CATEGORICAL_FIRMOGRAPHIC_FEATURES:
                    mapping = self.metadata.category_mappings.get(col_name, {})
                    if str(raw_val) not in mapping:
                        raise InvalidFeatureInputError(
                            f"Unknown category {raw_val!r} for feature {col_name!r}"
                        )
                    matrix[row_idx, col_idx] = float(mapping[str(raw_val)])
                else:
                    matrix[row_idx, col_idx] = float(raw_val)
        return matrix

    def predict_proba_matrix(self, matrix: NDArray[np.float64]) -> NDArray[np.float64]:
        """Return positive-class churn probabilities for an already-encoded feature matrix."""
        if matrix.shape[0] == 0:
            return np.empty((0,), dtype=np.float64)
        raw_probs = np.asarray(self.model.predict_proba(matrix), dtype=np.float64)
        if raw_probs.ndim == 2 and raw_probs.shape[1] >= 2:
            probs = raw_probs[:, 1]
        else:
            probs = raw_probs.reshape(-1)
        return np.clip(probs, 0.0, 1.0)

    def predict_proba(self, features: ChurnFeatureVector) -> float:
        """Predict positive-class churn probability in ``[0.0, 1.0]`` for one account."""
        matrix = self.encode_features(features)
        return float(self.predict_proba_matrix(matrix)[0])

    def get_tree_explainer(self) -> Any:
        """Return a cached ``shap.TreeExplainer`` instance for this artifact's model."""
        with self._explainer_lock:
            if self._explainer is None:
                self._explainer = shap.TreeExplainer(self.model)
            return self._explainer


def _resolve_latest_version(registry_path: Path) -> str:
    if not registry_path.is_dir():
        raise ModelArtifactNotFoundError(f"Model registry directory not found: {registry_path}")
    candidates = sorted(
        entry.name
        for entry in registry_path.iterdir()
        if entry.is_dir()
        and (entry / "model.joblib").is_file()
        and (entry / "metadata.json").is_file()
    )
    if not candidates:
        raise ModelArtifactNotFoundError(
            f"No verified model versions found in registry: {registry_path}"
        )
    return candidates[-1]


def load_verified_model(
    registry_dir: str | Path,
    version: str | None = None,
) -> ChurnModelArtifact:
    """Load ``<version>/model.joblib`` after verifying its SHA-256 against ``metadata.json``."""
    registry_path = Path(registry_dir).resolve()
    target_version = (
        _resolve_latest_version(registry_path)
        if version is None
        else _validate_version_segment(version)
    )
    version_dir = (registry_path / target_version).resolve()
    if version_dir.parent != registry_path:
        raise InvalidFeatureInputError(f"Model version path escapes registry: {target_version!r}")

    model_path = version_dir / "model.joblib"
    metadata_path = version_dir / "metadata.json"
    if not model_path.is_file() or not metadata_path.is_file():
        raise ModelArtifactNotFoundError(
            f"Missing model.joblib or metadata.json for version {target_version!r} "
            f"in {registry_path}"
        )

    metadata = ChurnModelMetadata.model_validate_json(metadata_path.read_text(encoding="utf-8"))
    if metadata.model_version != target_version:
        raise ModelChecksumMismatchError(
            f"Metadata model_version {metadata.model_version!r} does not match {target_version!r}"
        )
    if tuple(metadata.feature_names) != ALL_CHURN_FEATURES:
        raise InvalidFeatureInputError(
            f"Model feature_names {metadata.feature_names!r} mismatch expected "
            f"{ALL_CHURN_FEATURES!r}"
        )

    actual_sha256 = _compute_file_sha256(model_path)
    if not hmac.compare_digest(actual_sha256.lower(), metadata.sha256.lower()):
        raise ModelChecksumMismatchError(
            f"SHA-256 mismatch for {model_path}: expected {metadata.sha256}, got {actual_sha256}"
        )

    loaded = joblib.load(model_path)
    estimator = loaded["model"] if isinstance(loaded, dict) and "model" in loaded else loaded
    return ChurnModelArtifact(
        model=estimator,
        metadata=metadata,
        artifact_path=model_path,
        metadata_path=metadata_path,
    )


def generate_synthetic_churn_dataset(
    n_samples: int = 400,
    random_state: int = 42,
) -> tuple[list[ChurnFeatureVector], list[int]]:
    """Generate a deterministic synthetic B2B SaaS churn dataset for training and tests."""
    if n_samples < 20:
        raise ValueError("n_samples must be at least 20")

    rng = np.random.default_rng(random_state)
    industries = tuple(DEFAULT_CATEGORY_MAPPINGS["industry"].keys())
    sizes = tuple(DEFAULT_CATEGORY_MAPPINGS["company_size"].keys())
    regions = tuple(DEFAULT_CATEGORY_MAPPINGS["region"].keys())

    records: list[ChurnFeatureVector] = []
    labels: list[int] = []
    for _ in range(n_samples):
        industry = str(rng.choice(industries))
        company_size = str(rng.choice(sizes))
        region = str(rng.choice(regions))
        tenure = float(np.round(rng.uniform(1.0, 60.0), 1))
        support_hrs = float(np.round(rng.uniform(1.0, 72.0), 2))
        onboarding_pct = float(np.round(rng.uniform(0.0, 100.0), 2))
        seat_util_pct = float(np.round(rng.uniform(0.0, 100.0), 2))
        discount_pct = float(np.round(rng.uniform(0.0, 35.0), 2))

        size_risk = {"smb": 0.45, "mid_market": 0.1, "enterprise": -0.35}[company_size]
        logit = (
            -0.3
            + size_risk
            - 0.025 * tenure
            + 0.045 * support_hrs
            - 0.032 * onboarding_pct
            - 0.035 * seat_util_pct
            + 0.015 * discount_pct
            + float(rng.normal(0.0, 0.25))
        )
        prob = 1.0 / (1.0 + math.exp(-logit))
        label = 1 if prob >= 0.5 else 0

        records.append(
            ChurnFeatureVector(
                industry=industry,
                company_size=company_size,
                region=region,
                tenure_months=tenure,
                support_response_hrs=support_hrs,
                onboarding_completion_pct=onboarding_pct,
                seat_utilization_pct=seat_util_pct,
                discount_pct=discount_pct,
            )
        )
        labels.append(label)

    return records, labels


def _build_estimator(model_type: ModelType, random_state: int) -> Any:
    if model_type == "xgboost":
        return xgb.XGBClassifier(
            n_estimators=40,
            max_depth=4,
            learning_rate=0.1,
            subsample=0.9,
            colsample_bytree=1.0,
            random_state=random_state,
            eval_metric="logloss",
            n_jobs=1,
        )
    if model_type == "gradient_boosting":
        return GradientBoostingClassifier(
            n_estimators=40,
            max_depth=3,
            learning_rate=0.1,
            random_state=random_state,
        )
    if model_type == "random_forest":
        return RandomForestClassifier(
            n_estimators=40,
            max_depth=5,
            random_state=random_state,
            n_jobs=1,
        )
    raise InvalidFeatureInputError(f"Unsupported model_type: {model_type!r}")


def _build_category_mappings(
    records: Sequence[ChurnFeatureVector],
) -> dict[str, dict[str, int]]:
    mappings: dict[str, dict[str, int]] = {
        feat: dict(DEFAULT_CATEGORY_MAPPINGS[feat]) for feat in CATEGORICAL_FIRMOGRAPHIC_FEATURES
    }
    for record in records:
        for feat in CATEGORICAL_FIRMOGRAPHIC_FEATURES:
            val = str(getattr(record, feat))
            if val not in mappings[feat]:
                mappings[feat][val] = len(mappings[feat])
    return mappings


def train_and_save_churn_model(
    registry_dir: str | Path,
    *,
    version: str = "v1.0.0",
    records: Sequence[ChurnFeatureVector] | None = None,
    labels: Sequence[int] | None = None,
    n_samples: int = 400,
    random_state: int = 42,
    model_type: ModelType = "xgboost",
) -> ChurnModelArtifact:
    """Train a deterministic tree churn model and persist a SHA-256 verified bundle."""
    safe_version = _validate_version_segment(version)
    if (records is None) != (labels is None):
        raise InvalidFeatureInputError("records and labels must both be provided or both omitted")

    if records is None or labels is None:
        train_records, train_labels = generate_synthetic_churn_dataset(
            n_samples=n_samples,
            random_state=random_state,
        )
    else:
        if len(records) != len(labels) or len(records) == 0:
            raise InvalidFeatureInputError("records and labels must be non-empty and equal length")
        train_records = list(records)
        train_labels = [int(lbl) for lbl in labels]

    category_mappings = _build_category_mappings(train_records)
    temp_metadata = ChurnModelMetadata(
        model_version=safe_version,
        model_type=model_type,
        sha256="0" * 64,
        feature_names=ALL_CHURN_FEATURES,
        category_mappings=category_mappings,
        trained_at=datetime.now(UTC),
    )
    temp_artifact = ChurnModelArtifact(
        model=None,
        metadata=temp_metadata,
        artifact_path=Path("."),
        metadata_path=Path("."),
    )
    x_matrix = temp_artifact.encode_batch(train_records)
    y_array = np.asarray(train_labels, dtype=np.int64)

    estimator = _build_estimator(model_type, random_state=random_state)
    estimator.fit(x_matrix, y_array)

    raw_probs = np.asarray(estimator.predict_proba(x_matrix), dtype=np.float64)
    pos_probs = raw_probs[:, 1] if raw_probs.ndim == 2 and raw_probs.shape[1] >= 2 else raw_probs
    preds = (pos_probs >= 0.5).astype(np.int64)

    metrics: dict[str, float] = {
        "train_samples": float(len(train_records)),
        "accuracy": float(accuracy_score(y_array, preds)),
        "brier_score": float(brier_score_loss(y_array, pos_probs)),
    }
    if len(np.unique(y_array)) > 1:
        metrics["roc_auc"] = float(roc_auc_score(y_array, pos_probs))

    registry_path = Path(registry_dir).resolve()
    version_dir = registry_path / safe_version
    version_dir.mkdir(parents=True, exist_ok=True)
    model_path = version_dir / "model.joblib"
    metadata_path = version_dir / "metadata.json"

    joblib.dump(estimator, model_path)
    sha256_hex = _compute_file_sha256(model_path)

    final_metadata = ChurnModelMetadata(
        model_version=safe_version,
        model_type=model_type,
        sha256=sha256_hex,
        feature_names=ALL_CHURN_FEATURES,
        category_mappings=category_mappings,
        trained_at=datetime.now(UTC),
        metrics=metrics,
    )
    metadata_path.write_text(final_metadata.model_dump_json(indent=2), encoding="utf-8")
    return load_verified_model(registry_path, version=safe_version)


def _extract_positive_shap(
    explainer: Any,
    row_matrix: NDArray[np.float64],
) -> tuple[float, NDArray[np.float64]]:
    raw_shap = explainer.shap_values(row_matrix)
    if isinstance(raw_shap, list):
        pos_arr = np.asarray(raw_shap[-1], dtype=np.float64)
        row_shap = pos_arr[0]
    else:
        arr = np.asarray(raw_shap, dtype=np.float64)
        if arr.ndim == 3:
            row_shap = arr[0, :, -1]
        elif arr.ndim == 2:
            row_shap = arr[0]
        else:
            row_shap = arr.reshape(-1)

    raw_base = explainer.expected_value
    if isinstance(raw_base, (list, tuple, np.ndarray)):
        base_arr = np.asarray(raw_base, dtype=np.float64).reshape(-1)
        base_val = float(base_arr[-1])
    else:
        base_val = float(raw_base)

    return base_val, row_shap


def _format_action_summary(feature: str, old_val: float, new_val: float) -> str:
    label, unit = _LEVER_LABELS[feature]
    verb = "Increase" if new_val > old_val else "Reduce"
    return f"{verb} {label} from {old_val:.2f}{unit} to {new_val:.2f}{unit}"


def _build_lever_grids(
    original_actions: Mapping[str, float],
    grid_points: int,
) -> dict[str, tuple[float, ...]]:
    grids: dict[str, tuple[float, ...]] = {}
    for feat in ACTIONABLE_LEVER_FEATURES:
        low, high = ACTIONABLE_LEVER_BOUNDS[feat]
        current = _clamp(original_actions[feat], low, high)
        linspace_vals = [float(round(v, 4)) for v in np.linspace(low, high, grid_points)]
        unique_vals = sorted({low, high, current, *linspace_vals})
        grids[feat] = tuple(unique_vals)
    return grids


def _verify_locked_features_unchanged(
    original: ChurnFeatureVector,
    candidate: ChurnFeatureVector,
) -> None:
    for feat in LOCKED_FIRMOGRAPHIC_FEATURES:
        if getattr(original, feat) != getattr(candidate, feat):
            raise LockedFeatureMutationError(
                f"Counterfactual mutated locked firmographic feature {feat!r}"
            )


class ChurnDecisionEngine:
    """High-level churn scoring, ESV ranking, TreeSHAP explanation, and recourse engine."""

    def __init__(
        self,
        artifact: ChurnModelArtifact,
        cache: CacheBackend | None = None,
    ) -> None:
        self.artifact = artifact
        self.cache = cache

    @classmethod
    def from_registry(
        cls,
        registry_dir: str | Path,
        *,
        version: str | None = None,
        cache: CacheBackend | None = None,
    ) -> ChurnDecisionEngine:
        """Instantiate an engine by loading and verifying a model from ``registry_dir``."""
        artifact = load_verified_model(registry_dir, version=version)
        return cls(artifact=artifact, cache=cache)

    def score_account(self, account: ChurnAccountInput) -> ChurnQueueItem:
        """Score a single account and compute its Expected Save Value."""
        prob = self.artifact.predict_proba(account.features)
        saveability = (
            estimate_saveability(account.features)
            if account.saveability is None
            else _clamp(account.saveability, 0.0, 1.0)
        )
        esv = compute_expected_save_value(account.arr, prob, saveability)
        return ChurnQueueItem(
            tenant_id=account.tenant_id,
            account_id=account.account_id,
            account_name=account.account_name,
            arr=account.arr,
            churn_probability=prob,
            saveability=saveability,
            expected_save_value=esv,
            model_version=self.artifact.metadata.model_version,
            features=account.features,
        )

    def rank_queue(self, accounts: Sequence[ChurnAccountInput]) -> list[ChurnQueueItem]:
        """Score accounts and rank them descending by Expected Save Value."""
        if not accounts:
            return []
        matrix = self.artifact.encode_batch([acct.features for acct in accounts])
        probs = self.artifact.predict_proba_matrix(matrix)
        items: list[ChurnQueueItem] = []
        for acct, prob in zip(accounts, probs, strict=True):
            saveability = (
                estimate_saveability(acct.features)
                if acct.saveability is None
                else _clamp(acct.saveability, 0.0, 1.0)
            )
            esv = compute_expected_save_value(acct.arr, float(prob), saveability)
            items.append(
                ChurnQueueItem(
                    tenant_id=acct.tenant_id,
                    account_id=acct.account_id,
                    account_name=acct.account_name,
                    arr=acct.arr,
                    churn_probability=float(prob),
                    saveability=saveability,
                    expected_save_value=esv,
                    model_version=self.artifact.metadata.model_version,
                    features=acct.features,
                )
            )
        items.sort(
            key=lambda item: (
                -item.expected_save_value,
                -item.churn_probability,
                -item.arr,
                item.account_id,
            )
        )
        return items

    def _read_cached_explanation(self, cache_key: str) -> ChurnExplanation | None:
        if self.cache is None:
            return None
        cached = self.cache.get(cache_key)
        if cached is None:
            return None
        if isinstance(cached, ChurnExplanation):
            return cached.model_copy(update={"cache_hit": True})
        if isinstance(cached, (str, bytes)):
            parsed = json.loads(cached)
            return ChurnExplanation.model_validate(parsed).model_copy(update={"cache_hit": True})
        if isinstance(cached, Mapping):
            return ChurnExplanation.model_validate(dict(cached)).model_copy(
                update={"cache_hit": True}
            )
        return None

    def explain_account(
        self,
        account: ChurnAccountInput,
        *,
        top_k: int = 4,
    ) -> ChurnExplanation:
        """Compute or retrieve cached TreeSHAP driver attributions for ``account``."""
        if top_k <= 0:
            raise InvalidFeatureInputError("top_k must be positive")

        model_version = self.artifact.metadata.model_version
        cache_key = build_shap_cache_key(
            account.tenant_id, account.account_id, model_version, features=account.features
        )
        cached = self._read_cached_explanation(cache_key)
        if cached is not None:
            return ChurnExplanation(
                tenant_id=cached.tenant_id,
                account_id=cached.account_id,
                model_version=cached.model_version,
                base_value=cached.base_value,
                churn_probability=cached.churn_probability,
                attributions=cached.attributions,
                top_positive_drivers=cached.top_positive_drivers[:top_k],
                top_negative_drivers=cached.top_negative_drivers[:top_k],
                cache_hit=True,
            )

        matrix = self.artifact.encode_features(account.features)
        prob = float(self.artifact.predict_proba_matrix(matrix)[0])
        explainer = self.artifact.get_tree_explainer()
        base_val, shap_row = _extract_positive_shap(explainer, matrix)

        attributions: list[FeatureAttribution] = []
        actionable_set = set(ACTIONABLE_LEVER_FEATURES)
        for idx, feat_name in enumerate(self.artifact.metadata.feature_names):
            shap_val = float(shap_row[idx])
            if shap_val > _SHAP_ZERO_TOLERANCE:
                direction: Literal["increases_risk", "decreases_risk", "neutral"] = "increases_risk"
            elif shap_val < -_SHAP_ZERO_TOLERANCE:
                direction = "decreases_risk"
            else:
                direction = "neutral"

            raw_val = getattr(account.features, feat_name)
            attributions.append(
                FeatureAttribution(
                    feature=feat_name,
                    value=raw_val if isinstance(raw_val, str) else float(raw_val),
                    shap_value=shap_val,
                    direction=direction,
                    is_actionable=feat_name in actionable_set,
                )
            )

        attributions.sort(key=lambda item: (-abs(item.shap_value), item.feature))
        positives = sorted(
            [attr for attr in attributions if attr.shap_value > _SHAP_ZERO_TOLERANCE],
            key=lambda item: (-item.shap_value, item.feature),
        )
        negatives = sorted(
            [attr for attr in attributions if attr.shap_value < -_SHAP_ZERO_TOLERANCE],
            key=lambda item: (item.shap_value, item.feature),
        )

        explanation = ChurnExplanation(
            tenant_id=account.tenant_id,
            account_id=account.account_id,
            model_version=model_version,
            base_value=base_val,
            churn_probability=prob,
            attributions=attributions,
            top_positive_drivers=positives,
            top_negative_drivers=negatives,
            cache_hit=False,
        )
        if self.cache is not None:
            self.cache.set(cache_key, explanation.model_dump(mode="json"))

        return ChurnExplanation(
            tenant_id=explanation.tenant_id,
            account_id=explanation.account_id,
            model_version=explanation.model_version,
            base_value=explanation.base_value,
            churn_probability=explanation.churn_probability,
            attributions=explanation.attributions,
            top_positive_drivers=explanation.top_positive_drivers[:top_k],
            top_negative_drivers=explanation.top_negative_drivers[:top_k],
            cache_hit=False,
        )

    def recommend_recourse(
        self,
        account: ChurnAccountInput,
        *,
        target_prob: float = 0.35,
    ) -> CounterfactualRecourse:
        """Find lowest-effort actionable-lever recourse keeping firmographics locked."""
        if not math.isfinite(target_prob) or not 0.0 <= target_prob <= 1.0:
            raise InvalidFeatureInputError("target_prob must be in [0.0, 1.0]")

        features = account.features
        base_matrix = self.artifact.encode_features(features)
        original_prob = float(self.artifact.predict_proba_matrix(base_matrix)[0])
        saveability = (
            estimate_saveability(features)
            if account.saveability is None
            else _clamp(account.saveability, 0.0, 1.0)
        )
        model_version = self.artifact.metadata.model_version

        if original_prob <= target_prob:
            return CounterfactualRecourse(
                tenant_id=account.tenant_id,
                account_id=account.account_id,
                model_version=model_version,
                original_prob=original_prob,
                projected_prob=original_prob,
                target_prob=target_prob,
                target_reached=True,
                expected_save_value_gain=0.0,
                total_effort=0.0,
                recommended_actions=[],
                original_features=features,
                counterfactual_features=features,
                locked_features_preserved=True,
            )

        orig_actions = features.actionable_dict()
        lever_indices = {
            feat: self.artifact.metadata.feature_names.index(feat)
            for feat in ACTIONABLE_LEVER_FEATURES
        }
        candidate_vectors = self._generate_recourse_candidates(orig_actions)

        cand_matrix = np.repeat(base_matrix, len(candidate_vectors), axis=0)
        efforts: list[float] = []
        for row_idx, vec in enumerate(candidate_vectors):
            effort = 0.0
            changed_count = 0
            for feat, val in zip(ACTIONABLE_LEVER_FEATURES, vec, strict=True):
                cand_matrix[row_idx, lever_indices[feat]] = val
                delta = abs(val - orig_actions[feat])
                if delta > 1e-6:
                    low, high = ACTIONABLE_LEVER_BOUNDS[feat]
                    effort += delta / (high - low)
                    changed_count += 1
            efforts.append(effort + _SPARSITY_PENALTY * changed_count)

        cand_probs = self.artifact.predict_proba_matrix(cand_matrix)
        best_idx = self._select_best_candidate(
            cand_probs=cand_probs,
            efforts=efforts,
            original_prob=original_prob,
            target_prob=target_prob,
        )

        if best_idx is None:
            return CounterfactualRecourse(
                tenant_id=account.tenant_id,
                account_id=account.account_id,
                model_version=model_version,
                original_prob=original_prob,
                projected_prob=original_prob,
                target_prob=target_prob,
                target_reached=False,
                expected_save_value_gain=0.0,
                total_effort=0.0,
                recommended_actions=[],
                original_features=features,
                counterfactual_features=features,
                locked_features_preserved=True,
            )

        chosen_vec = candidate_vectors[best_idx]
        projected_prob = float(cand_probs[best_idx])
        locked_values = features.locked_dict()
        updated_actions = {
            feat: float(val)
            for feat, val in zip(ACTIONABLE_LEVER_FEATURES, chosen_vec, strict=True)
        }
        cf_features = ChurnFeatureVector(
            industry=str(locked_values["industry"]),
            company_size=str(locked_values["company_size"]),
            region=str(locked_values["region"]),
            tenure_months=float(locked_values["tenure_months"]),
            support_response_hrs=updated_actions["support_response_hrs"],
            onboarding_completion_pct=updated_actions["onboarding_completion_pct"],
            seat_utilization_pct=updated_actions["seat_utilization_pct"],
            discount_pct=updated_actions["discount_pct"],
        )
        _verify_locked_features_unchanged(features, cf_features)

        actions: list[RecourseAction] = []
        raw_effort = 0.0
        for feat in ACTIONABLE_LEVER_FEATURES:
            old_val = orig_actions[feat]
            new_val = updated_actions[feat]
            delta = new_val - old_val
            if abs(delta) <= 1e-6:
                continue
            low, high = ACTIONABLE_LEVER_BOUNDS[feat]
            norm_effort = abs(delta) / (high - low)
            raw_effort += norm_effort
            actions.append(
                RecourseAction(
                    feature=feat,
                    current_value=old_val,
                    recommended_value=new_val,
                    delta=delta,
                    normalized_effort=round(norm_effort, 6),
                    action_summary=_format_action_summary(feat, old_val, new_val),
                )
            )
        actions.sort(key=lambda act: (-act.normalized_effort, act.feature))

        esv_gain = account.arr * max(0.0, original_prob - projected_prob) * saveability
        return CounterfactualRecourse(
            tenant_id=account.tenant_id,
            account_id=account.account_id,
            model_version=model_version,
            original_prob=original_prob,
            projected_prob=projected_prob,
            target_prob=target_prob,
            target_reached=projected_prob <= target_prob,
            expected_save_value_gain=esv_gain,
            total_effort=round(raw_effort, 6),
            recommended_actions=actions,
            original_features=features,
            counterfactual_features=cf_features,
            locked_features_preserved=True,
        )

    @staticmethod
    def _generate_recourse_candidates(
        orig_actions: Mapping[str, float],
    ) -> list[tuple[float, float, float, float]]:
        base_tuple = tuple(float(orig_actions[feat]) for feat in ACTIONABLE_LEVER_FEATURES)
        seen: set[tuple[float, float, float, float]] = set()

        # 1-lever perturbations (fine resolution)
        fine_grids = _build_lever_grids(orig_actions, grid_points=13)
        for idx, feat in enumerate(ACTIONABLE_LEVER_FEATURES):
            for val in fine_grids[feat]:
                cand = list(base_tuple)
                cand[idx] = val
                seen.add((cand[0], cand[1], cand[2], cand[3]))

        # 2-lever perturbations (medium resolution)
        med_grids = _build_lever_grids(orig_actions, grid_points=7)
        for idx_a, idx_b in combinations(range(len(ACTIONABLE_LEVER_FEATURES)), 2):
            feat_a = ACTIONABLE_LEVER_FEATURES[idx_a]
            feat_b = ACTIONABLE_LEVER_FEATURES[idx_b]
            for val_a, val_b in product(med_grids[feat_a], med_grids[feat_b]):
                cand = list(base_tuple)
                cand[idx_a] = val_a
                cand[idx_b] = val_b
                seen.add((cand[0], cand[1], cand[2], cand[3]))

        # 4-lever coarse sweep so joint multi-lever solutions are always reachable
        coarse_grids = _build_lever_grids(orig_actions, grid_points=4)
        for combo in product(
            coarse_grids["support_response_hrs"],
            coarse_grids["onboarding_completion_pct"],
            coarse_grids["seat_utilization_pct"],
            coarse_grids["discount_pct"],
        ):
            seen.add(combo)

        seen.discard((base_tuple[0], base_tuple[1], base_tuple[2], base_tuple[3]))
        return sorted(seen)

    @staticmethod
    def _select_best_candidate(
        *,
        cand_probs: NDArray[np.float64],
        efforts: Sequence[float],
        original_prob: float,
        target_prob: float,
    ) -> int | None:
        target_indices = [idx for idx, prob in enumerate(cand_probs) if float(prob) <= target_prob]
        if target_indices:
            return min(
                target_indices,
                key=lambda idx: (efforts[idx], float(cand_probs[idx]), idx),
            )

        improving_indices = [
            idx for idx, prob in enumerate(cand_probs) if float(prob) < original_prob - 1e-6
        ]
        if improving_indices:
            return min(
                improving_indices,
                key=lambda idx: (float(cand_probs[idx]), efforts[idx], idx),
            )
        return None
