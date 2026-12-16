"""Core configuration, security, caching, and database primitives."""

from app.core.cache import CacheBackend, InMemoryCache, RedisCache, create_cache
from app.core.config import Settings, get_settings
from app.core.database import (
    DatabaseManager,
    DuckDBManager,
    get_database_manager,
    get_db_session,
    get_duckdb_manager,
    normalize_async_database_url,
)
from app.core.security import (
    CurrentUser,
    Role,
    create_access_token,
    decode_access_token,
    enforce_tenant_access,
    get_current_user,
    hash_password,
    require_roles,
    verify_password,
)

__all__ = [
    "CacheBackend",
    "CurrentUser",
    "DatabaseManager",
    "DuckDBManager",
    "InMemoryCache",
    "RedisCache",
    "Role",
    "Settings",
    "create_access_token",
    "create_cache",
    "decode_access_token",
    "enforce_tenant_access",
    "get_current_user",
    "get_database_manager",
    "get_db_session",
    "get_duckdb_manager",
    "get_settings",
    "hash_password",
    "normalize_async_database_url",
    "require_roles",
    "verify_password",
]
