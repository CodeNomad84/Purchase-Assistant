from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ASYNC_POSTGRES_SCHEME = "postgresql+asyncpg://"


class Settings(BaseSettings):
    """Validated runtime settings, read from environment variables (and a local .env)."""

    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", frozen=True, hide_input_in_errors=True
    )

    app_env: Literal["local", "test", "staging", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = False
    database_url: SecretStr
    db_pool_size: int = 5
    db_connect_timeout_seconds: float = 3.0
    # DEVELOPMENT ONLY: identifies the caller by an unauthenticated header. Never in staging/prod.
    dev_auth_enabled: bool = True
    # Private upload storage (never under a web-served directory).
    storage_dir: str = "var/uploads"
    max_upload_bytes: int = 20 * 1024 * 1024  # provisional demo limit
    unit_aliases_file: str | None = None  # optional JSON {alias: CANONICAL}; see .env.example
    max_import_rows: int = 20_000
    # External search. "auto" = a live provider if its key is set, else the labeled demo provider.
    search_provider: Literal["auto", "demo", "tavily", "serper"] = "auto"
    tavily_api_key: SecretStr | None = None
    serper_api_key: SecretStr | None = None
    search_timeout_seconds: float = 10.0
    search_max_results: int = 8
    # Demo defaults, not universal freshness guarantees (a short TTL does not prove live stock).
    discovery_ttl_seconds: int = 24 * 3600
    availability_ttl_seconds: int = 15 * 60
    search_failure_cooldown_seconds: int = 60
    search_min_refresh_interval_seconds: int = 10
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    @field_validator("database_url")
    @classmethod
    def _require_async_postgres(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(ASYNC_POSTGRES_SCHEME):
            # Message deliberately omits the value: it contains credentials.
            raise ValueError(f"DATABASE_URL must start with {ASYNC_POSTGRES_SCHEME}")
        return value

    @model_validator(mode="after")
    def _no_dev_auth_outside_local(self) -> "Settings":
        if self.dev_auth_enabled and self.app_env in ("staging", "production"):
            raise ValueError("DEV_AUTH_ENABLED must be false in staging/production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # populated from the environment
