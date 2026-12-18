"""Application configuration via pydantic-settings with fail-fast validation."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_DEV_TEST_ENVS: frozenset[str] = frozenset({"dev", "development", "test", "testing"})
_MIN_PROD_SECRET_LENGTH: int = 32
_KNOWN_PLACEHOLDER_SECRETS: frozenset[str] = frozenset(
    {
        "dev-only-change-me-replace-with-secure-random-secret",
        "changeme",
        "change-me",
        "secret",
        "dev-secret",
        "default-secret",
        "replace-me",
        "your-secret-key",
        "insecure-dev-secret",
        "jwt-secret",
    }
)
_DEFAULT_DEV_JWT_SECRET: str = "dev-only-change-me-replace-with-secure-random-secret"
_DEFAULT_DEV_DB_URL: str = "postgresql://udios:udios_dev_password@localhost:5432/udios"


def _parse_cors_origins(value: Any) -> list[str]:
    """Parse CORS origins from a comma-separated string, JSON array string, or list."""
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError("CORS_ORIGINS JSON value is invalid.") from exc
            if not isinstance(parsed, list):
                raise ValueError("CORS_ORIGINS JSON value must be a list of strings.")
            return [str(item).strip() for item in parsed if str(item).strip()]
        return [item.strip() for item in stripped.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError("CORS_ORIGINS must be a comma-separated string or list of strings.")


class Settings(BaseSettings):
    """Typed application settings aligned with `.env.example`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    log_level: str = "INFO"

    database_url: str = _DEFAULT_DEV_DB_URL
    olap_engine: Literal["duckdb", "clickhouse"] = "duckdb"
    olap_db_path: str = "./data/olap/udios.duckdb"
    clickhouse_url: str = "http://localhost:8123"
    clickhouse_database: str = "udios"
    clickhouse_user: str | None = None
    clickhouse_password: str | None = None
    clickhouse_timeout_seconds: float = Field(default=10.0, gt=0.0)
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret_key: str = _DEFAULT_DEV_JWT_SECRET
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=30, gt=0)

    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://localhost:3000"]
    )

    model_registry_dir: str = "./data/models"
    kpi_anomaly_z_threshold: float = Field(default=2.5, gt=0.0)

    @field_validator("app_env", mode="before")
    @classmethod
    def _normalize_app_env(cls, value: Any) -> str:
        text = str(value).strip().lower()
        if not text:
            raise ValueError("APP_ENV must not be empty.")
        return text

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: Any) -> str:
        text = str(value).strip().upper()
        if not text:
            raise ValueError("LOG_LEVEL must not be empty.")
        return text

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _validate_cors_origins_type(cls, value: Any) -> list[str]:
        return _parse_cors_origins(value)

    @field_validator("jwt_secret_key")
    @classmethod
    def _validate_jwt_secret_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("JWT_SECRET_KEY must not be empty or whitespace.")
        return value

    @model_validator(mode="after")
    def _validate_environment_security(self) -> Settings:
        if self.app_env in _DEV_TEST_ENVS:
            return self

        secret = self.jwt_secret_key.strip()
        if len(secret) < _MIN_PROD_SECRET_LENGTH:
            raise ValueError(
                f"JWT_SECRET_KEY must be at least {_MIN_PROD_SECRET_LENGTH} characters "
                f"in '{self.app_env}' environment."
            )
        lowered = secret.lower()
        if lowered in _KNOWN_PLACEHOLDER_SECRETS or "change-me" in lowered or "changeme" in lowered:
            raise ValueError(
                f"JWT_SECRET_KEY uses a placeholder secret, which is forbidden in '{self.app_env}'."
            )
        if any("*" in origin for origin in self.cors_origins):
            raise ValueError(f"Wildcard CORS_ORIGINS is forbidden in '{self.app_env}' environment.")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
