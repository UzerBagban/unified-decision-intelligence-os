"""Unit tests for the UDIOS Churn Decision Engine."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.engines.churn_decision import (
    ACTIONABLE_LEVER_BOUNDS,
    ACTIONABLE_LEVER_FEATURES,
    ALL_CHURN_FEATURES,
    LOCKED_FIRMOGRAPHIC_FEATURES,
    ChurnAccountInput,
    ChurnDecisionEngine,
    ChurnFeatureVector,
    InMemoryCache,
    InvalidFeatureInputError,
    ModelArtifactNotFoundError,
    ModelChecksumMismatchError,
    ModelType,
    build_shap_cache_key,
    compute_expected_save_value,
    estimate_saveability,
    load_verified_model,
    train_and_save_churn_model,
)


def _high_risk_features() -> ChurnFeatureVector:
    return ChurnFeatureVector(
        industry="fintech",
        company_size="mid_market",
        region="emea",
        tenure_months=6.0,
        support_response_hrs=60.0,
        onboarding_completion_pct=15.0,
        seat_utilization_pct=18.0,
        discount_pct=5.0,
    )


def _low_risk_features() -> ChurnFeatureVector:
    return ChurnFeatureVector(
        industry="saas",
        company_size="enterprise",
        region="na",
        tenure_months=48.0,
        support_response_hrs=2.0,
        onboarding_completion_pct=96.0,
        seat_utilization_pct=92.0,
        discount_pct=10.0,
    )


class _SpyCache(InMemoryCache):
    """InMemoryCache subclass that tracks get/set call counts."""

    def __init__(self) -> None:
        super().__init__()
        self.get_calls = 0
        self.set_calls = 0

    def get(self, key: str) -> Any | None:
        self.get_calls += 1
        return super().get(key)

    def set(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        self.set_calls += 1
        super().set(key, value, ttl_seconds=ttl_seconds)


def test_feature_schema_constants_and_bounds() -> None:
    """Verify locked firmographic and actionable lever feature schema constants."""
    assert LOCKED_FIRMOGRAPHIC_FEATURES == (
        "industry",
        "company_size",
        "region",
        "tenure_months",
    )
    assert ACTIONABLE_LEVER_FEATURES == (
        "support_response_hrs",
        "onboarding_completion_pct",
        "seat_utilization_pct",
        "discount_pct",
    )
    assert ALL_CHURN_FEATURES == LOCKED_FIRMOGRAPHIC_FEATURES + ACTIONABLE_LEVER_FEATURES
    assert set(ACTIONABLE_LEVER_BOUNDS) == set(ACTIONABLE_LEVER_FEATURES)
    for low, high in ACTIONABLE_LEVER_BOUNDS.values():
        assert low < high


def test_model_bundle_checksum_verification_and_tamper_rejection(tmp_path: Path) -> None:
    """Verify SHA-256 verification succeeds on valid bundles and rejects tampered files."""
    artifact = train_and_save_churn_model(
        tmp_path,
        version="v1.0.0",
        n_samples=160,
        random_state=7,
    )
    assert artifact.artifact_path.is_file()
    assert artifact.metadata_path.is_file()

    metadata_raw = json.loads(artifact.metadata_path.read_text(encoding="utf-8"))
    assert metadata_raw["model_version"] == "v1.0.0"
    assert len(metadata_raw["sha256"]) == 64
    assert tuple(metadata_raw["feature_names"]) == ALL_CHURN_FEATURES
    assert "trained_at" in metadata_raw

    # Loading with version=None selects the latest verified version.
    loaded_latest = load_verified_model(tmp_path)
    assert loaded_latest.metadata.model_version == "v1.0.0"
    assert loaded_latest.metadata.sha256 == artifact.metadata.sha256

    # Tampering with model.joblib must fail checksum verification before loading.
    original_bytes = artifact.artifact_path.read_bytes()
    artifact.artifact_path.write_bytes(original_bytes + b"tampered")
    with pytest.raises(ModelChecksumMismatchError, match="SHA-256 mismatch"):
        load_verified_model(tmp_path, version="v1.0.0")


def test_missing_or_unsafe_model_version_raises_clear_errors(tmp_path: Path) -> None:
    """Verify missing artifacts and path traversal version inputs raise explicit errors."""
    with pytest.raises(ModelArtifactNotFoundError):
        load_verified_model(tmp_path / "does-not-exist")

    with pytest.raises(ModelArtifactNotFoundError):
        load_verified_model(tmp_path, version="v9.9.9")

    with pytest.raises(InvalidFeatureInputError):
        load_verified_model(tmp_path, version="../escape")


def test_expected_save_value_formula_and_queue_ranking(tmp_path: Path) -> None:
    """Verify ESV = ARR * churn_prob * saveability and descending queue ranking."""
    artifact = train_and_save_churn_model(
        tmp_path,
        version="v1.0.0",
        n_samples=200,
        random_state=42,
    )
    engine = ChurnDecisionEngine(artifact=artifact)

    # Direct formula check + bounds clamping
    assert compute_expected_save_value(100_000.0, 0.8, 0.5) == pytest.approx(40_000.0)
    assert compute_expected_save_value(50_000.0, 1.5, -0.2) == pytest.approx(0.0)

    high_saveability = estimate_saveability(_high_risk_features())
    low_saveability = estimate_saveability(_low_risk_features())
    assert 0.0 <= low_saveability < high_saveability <= 1.0

    accounts = [
        ChurnAccountInput(
            tenant_id="tenant-a",
            account_id="acct-low-arr",
            account_name="Small At Risk",
            arr=12_000.0,
            features=_high_risk_features(),
        ),
        ChurnAccountInput(
            tenant_id="tenant-a",
            account_id="acct-healthy",
            account_name="Healthy Giant",
            arr=250_000.0,
            features=_low_risk_features(),
        ),
        ChurnAccountInput(
            tenant_id="tenant-a",
            account_id="acct-high-esv",
            account_name="Enterprise At Risk",
            arr=200_000.0,
            features=_high_risk_features(),
        ),
    ]

    ranked = engine.rank_queue(accounts)
    assert len(ranked) == 3
    esvs = [item.expected_save_value for item in ranked]
    assert esvs == sorted(esvs, reverse=True)
    assert ranked[0].account_id == "acct-high-esv"

    for item in ranked:
        expected = item.arr * item.churn_probability * item.saveability
        assert item.expected_save_value == pytest.approx(expected)


@pytest.mark.parametrize("model_type", ["xgboost", "gradient_boosting", "random_forest"])
def test_treeshap_attributions_and_in_memory_cache_roundtrip(
    tmp_path: Path,
    model_type: ModelType,
) -> None:
    """Verify TreeSHAP produces attributions and populates/reads InMemoryCache."""
    artifact = train_and_save_churn_model(
        tmp_path / model_type,
        version="v1.0.0",
        n_samples=150,
        random_state=11,
        model_type=model_type,
    )
    cache = _SpyCache()
    engine = ChurnDecisionEngine(artifact=artifact, cache=cache)
    account = ChurnAccountInput(
        tenant_id="tenant-1",
        account_id="acct-900",
        account_name="Acme Corp",
        arr=120_000.0,
        features=_high_risk_features(),
    )

    first = engine.explain_account(account, top_k=3)
    assert first.cache_hit is False
    assert len(first.attributions) == len(ALL_CHURN_FEATURES)
    assert len(first.top_positive_drivers) > 0
    assert all(attr.shap_value > 0 for attr in first.top_positive_drivers)
    assert all(attr.shap_value < 0 for attr in first.top_negative_drivers)
    assert cache.get_calls == 1
    assert cache.set_calls == 1

    cache_key = build_shap_cache_key("tenant-1", "acct-900", "v1.0.0", features=account.features)
    assert cache.get(cache_key) is not None

    # Second call for same tenant+account+version must hit cache without recomputing.
    second = engine.explain_account(account, top_k=3)
    assert second.cache_hit is True
    assert second.attributions == first.attributions
    assert second.top_positive_drivers == first.top_positive_drivers
    assert second.top_negative_drivers == first.top_negative_drivers
    assert cache.set_calls == 1

    # Different tenant must not reuse tenant-1's cache entry.
    other_tenant_acct = account.model_copy(update={"tenant_id": "tenant-2"})
    third = engine.explain_account(other_tenant_acct, top_k=3)
    assert third.cache_hit is False
    assert cache.set_calls == 2


def test_counterfactual_recourse_locks_firmographics_and_reduces_churn_risk(
    tmp_path: Path,
) -> None:
    """Verify counterfactual recourse keeps firmographics identical and lowers churn prob."""
    artifact = train_and_save_churn_model(
        tmp_path,
        version="v1.0.0",
        n_samples=250,
        random_state=42,
    )
    engine = ChurnDecisionEngine(artifact=artifact)
    high_risk_account = ChurnAccountInput(
        tenant_id="tenant-1",
        account_id="acct-risk-1",
        account_name="Risky Co",
        arr=180_000.0,
        features=_high_risk_features(),
    )

    recourse = engine.recommend_recourse(high_risk_account, target_prob=0.30)
    assert recourse.locked_features_preserved is True
    assert recourse.original_prob > 0.50
    assert recourse.projected_prob < recourse.original_prob
    assert recourse.expected_save_value_gain > 0.0
    assert len(recourse.recommended_actions) > 0

    # Strict check: every locked firmographic feature must be byte-for-byte identical.
    for locked_feat in LOCKED_FIRMOGRAPHIC_FEATURES:
        assert getattr(recourse.counterfactual_features, locked_feat) == getattr(
            recourse.original_features, locked_feat
        )

    # Strict check: every recommended action targets only actionable levers within bounds.
    for action in recourse.recommended_actions:
        assert action.feature in ACTIONABLE_LEVER_FEATURES
        low, high = ACTIONABLE_LEVER_BOUNDS[action.feature]
        assert low <= action.recommended_value <= high
        assert action.action_summary

    # Healthy account already below target needs no changes.
    healthy_account = ChurnAccountInput(
        tenant_id="tenant-1",
        account_id="acct-safe-1",
        account_name="Safe Co",
        arr=90_000.0,
        features=_low_risk_features(),
    )
    noop = engine.recommend_recourse(healthy_account, target_prob=0.40)
    assert noop.target_reached is True
    assert noop.projected_prob == noop.original_prob
    assert noop.recommended_actions == []
    assert noop.expected_save_value_gain == 0.0
    assert noop.locked_features_preserved is True


def test_in_memory_cache_delete_clear_and_validation() -> None:
    """Verify InMemoryCache basic lifecycle and validation."""
    cache = InMemoryCache(default_ttl_seconds=60)
    cache.set("k1", {"ok": True})
    assert cache.get("k1") == {"ok": True}
    assert cache.delete("k1") is True
    assert cache.delete("k1") is False
    assert cache.get("k1") is None

    cache.set("k2", 123)
    cache.clear()
    assert cache.get("k2") is None

    with pytest.raises(ValueError, match="positive"):
        InMemoryCache(default_ttl_seconds=0)


def test_shap_cache_key_tracks_features_and_recourse_preserves_high_discount(
    tmp_path: Path,
) -> None:
    """TreeSHAP cache keys vary with feature values and untouched discount_pct > 35 stays intact."""
    from app.engines.churn_decision import build_shap_cache_key, snapshot_to_churn_input
    from app.repositories.olap import AccountSnapshot

    feat_a = _high_risk_features()
    feat_b = feat_a.model_copy(update={"discount_pct": 42.0})
    assert build_shap_cache_key("t1", "a1", "v1.0.0", features=feat_a) != build_shap_cache_key(
        "t1", "a1", "v1.0.0", features=feat_b
    )

    artifact = train_and_save_churn_model(tmp_path, version="v1.0.0", n_samples=160, random_state=7)
    engine = ChurnDecisionEngine(artifact=artifact)
    acct_high_discount = ChurnAccountInput(
        tenant_id="t1",
        account_id="a1",
        account_name="High Discount Co",
        arr=100_000.0,
        features=feat_b,
    )
    recourse = engine.recommend_recourse(acct_high_discount, target_prob=0.30)
    discount_actions = [a for a in recourse.recommended_actions if a.feature == "discount_pct"]
    if not discount_actions:
        assert recourse.counterfactual_features.discount_pct == pytest.approx(42.0)

    zero_usage = AccountSnapshot(
        tenant_id="t1",
        account_id="a-zero",
        account_name="Zero Usage Co",
        snapshot_date=date(2026, 11, 1),
        region="na",
        channel="direct",
        segment="enterprise",
        plan_tier="scale",
        arr=50_000.0,
        churn_probability=0.75,
        saveability=0.65,
        expected_save_value=24_375.0,
        usage_score=0.0,
        tenure_months=10,
        seats=5,
        discount_pct=10.0,
    )
    converted = snapshot_to_churn_input(zero_usage)
    assert converted.features.seat_utilization_pct == pytest.approx(0.0)
    assert converted.saveability == pytest.approx(0.65)
