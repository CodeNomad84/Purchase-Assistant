from functools import lru_cache
from typing import Any, Literal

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
    # DEVELOPMENT ONLY: identifies the caller by an unauthenticated header. Never in staging/prod,
    # and mutually exclusive with OIDC: if an OIDC issuer is configured it defaults to off and
    # enabling both is refused at startup.
    dev_auth_enabled: bool = True
    # OpenID Connect (authorization code + PKCE). Provider-independent: discovery + JWKS.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None  # confidential clients only
    oidc_provider_id: str = "oidc"  # stored in users.identity_provider with the ``sub`` claim
    oidc_scopes: str = "openid email profile"
    oidc_allowed_algorithms: list[str] = ["RS256", "ES256"]
    oidc_clock_skew_seconds: int = 60
    oidc_http_timeout_seconds: float = 5.0
    oidc_login_ttl_seconds: int = 600
    oidc_jwks_min_refresh_seconds: int = 10  # throttle for refetch on an unknown key id
    # Plain-http issuers are accepted only in local/test (an isolated test provider).
    oidc_allow_insecure_http: bool = False
    public_api_url: str = "http://localhost:5000"  # origin the browser uses for the API
    web_base_url: str = "http://localhost:3000"  # where the browser lands after login/logout
    session_idle_minutes: int = 30
    session_absolute_hours: int = 8
    # Password reset links live for this long and are single use (hash stored, never the token).
    password_reset_ttl_minutes: int = 30
    # Dex's local password table (bundled identity provider). Leave unset unless the bundled Dex
    # uses a SQL database: without it, platform password resets return CAPABILITY_DISABLED instead
    # of pretending to have changed a credential nobody can use.
    dex_password_db_url: SecretStr | None = None
    # On-demand pg_dump output. Mount this on a dedicated named volume in production.
    backup_dir: str = "var/backups"
    backup_retention: int = 14
    pg_dump_path: str = "pg_dump"
    pg_dump_timeout_seconds: float = 600.0
    # Private upload storage (never under a web-served directory).
    storage_dir: str = "var/uploads"
    max_upload_bytes: int = 20 * 1024 * 1024  # provisional demo limit
    unit_aliases_file: str | None = None  # optional JSON {alias: CANONICAL}; see .env.example
    max_import_rows: int = 20_000
    # ClamAV clamd (host:port or unix:/path). Required in staging/production; when set, an
    # unreachable scanner rejects uploads (fail closed) in every environment.
    clamd_address: str | None = None
    clamd_connect_timeout_seconds: float = 3.0
    clamd_scan_timeout_seconds: float = 30.0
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

    @model_validator(mode="before")
    @classmethod
    def _dev_auth_off_when_oidc_configured(cls, data: Any) -> Any:
        if isinstance(data, dict):
            keys = {str(k).lower() for k in data}
            has_issuer = data.get("oidc_issuer") or data.get("OIDC_ISSUER")
            if has_issuer and "dev_auth_enabled" not in keys:
                data = {**data, "dev_auth_enabled": False}
        return data

    @model_validator(mode="after")
    def _platform_limits(self) -> "Settings":
        if not (5 <= self.password_reset_ttl_minutes <= 1440):
            raise ValueError("PASSWORD_RESET_TTL_MINUTES must be between 5 and 1440")
        if not (1 <= self.backup_retention <= 365):
            raise ValueError("BACKUP_RETENTION must be between 1 and 365")
        if self.pg_dump_timeout_seconds <= 0:
            raise ValueError("PG_DUMP_TIMEOUT_SECONDS must be positive")
        if not self.backup_dir.strip():
            raise ValueError("BACKUP_DIR must not be empty")
        return self

    @property
    def oidc_configured(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id)

    @property
    def secure_cookies(self) -> bool:
        return self.app_env in ("staging", "production")

    @model_validator(mode="after")
    def _auth_configuration(self) -> "Settings":
        if self.dev_auth_enabled and self.app_env in ("staging", "production"):
            raise ValueError("DEV_AUTH_ENABLED must be false in staging/production")
        if self.dev_auth_enabled and self.oidc_configured:
            raise ValueError("DEV_AUTH_ENABLED and OIDC are mutually exclusive")
        if bool(self.oidc_issuer) != bool(self.oidc_client_id):
            raise ValueError("OIDC_ISSUER and OIDC_CLIENT_ID must be set together")
        if self.app_env in ("staging", "production"):
            if not self.oidc_configured:
                raise ValueError("OIDC must be configured in staging/production")
            if self.oidc_allow_insecure_http:
                raise ValueError("OIDC_ALLOW_INSECURE_HTTP is only allowed in local/test")
            for url in (self.oidc_issuer, self.public_api_url, self.web_base_url):
                if not (url or "").startswith("https://"):
                    raise ValueError("OIDC and public URLs must use https in staging/production")
        elif self.oidc_issuer and not self.oidc_issuer.startswith("https://"):
            if not self.oidc_allow_insecure_http:
                raise ValueError("OIDC_ISSUER must use https (OIDC_ALLOW_INSECURE_HTTP for local)")
        if self.app_env in ("staging", "production") and not self.clamd_address:
            raise ValueError("CLAMD_ADDRESS (malware scanner) must be set in staging/production")
        if any(o.strip() in ("*", "null") for o in self.cors_origins):
            raise ValueError("CORS_ORIGINS must list explicit origins (credentials are allowed)")
        bad = {a for a in self.oidc_allowed_algorithms if not a.startswith(("RS", "ES", "PS"))}
        if bad or not self.oidc_allowed_algorithms:
            raise ValueError("OIDC_ALLOWED_ALGORITHMS must be asymmetric (RS*/ES*/PS*)")
        if not (1 <= self.session_idle_minutes <= self.session_absolute_hours * 60):
            raise ValueError("SESSION_IDLE_MINUTES must be within the absolute session lifetime")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # populated from the environment
