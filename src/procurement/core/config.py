import base64
import binascii
import re
from functools import lru_cache
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ASYNC_POSTGRES_SCHEME = "postgresql+asyncpg://"
_RP_ID = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")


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
    # Sessions slide forward on use, up to the absolute ceiling. 24h is the product default:
    # a working day never ends in a surprise sign-out, while an abandoned device still expires.
    session_ttl_hours: int = 24
    session_absolute_hours: int = 24 * 7
    # WebAuthn passkeys. RP ID defaults to the web host; set it explicitly for a parent domain
    # (e.g. example.com) when the app runs on app.example.com. Origins default to the web URL
    # plus CORS origins. Passkeys need a secure context: https, or localhost in local/test.
    webauthn_rp_id: str | None = None
    webauthn_rp_name: str = "TradeFlow"
    passkey_challenge_ttl_seconds: int = 300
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
    # Optional AI reading of uploads (classification + metadata only; line items always come from
    # the deterministic parser). Unset = the rule engine alone, and the preview says so: it never
    # claims an AI reading that did not run. OpenAI-compatible ``/chat/completions`` contract.
    ai_enabled: bool = True
    ai_api_base: str = "https://api.openai.com/v1"
    ai_api_key: SecretStr | None = None
    ai_model: str = "gpt-4o-mini"
    ai_vision_model: str = ""  # empty = images/scans are not sent to a model
    ai_timeout_seconds: float = 25.0
    ai_max_sample_chars: int = 12_000
    # Organization BYOK ("bring your own key"): saved keys are encrypted at rest with Fernet.
    # Without this key, saving a BYOK key is refused (CAPABILITY_DISABLED) rather than stored
    # in plaintext. Generate one with: python -c "from cryptography.fernet import Fernet;
    # print(Fernet.generate_key().decode())"
    ai_key_encryption_key: SecretStr | None = None
    # ClamAV clamd (host:port or unix:/path). Required in staging/production; when set, an
    # unreachable scanner rejects uploads (fail closed) in every environment.
    clamd_address: str | None = None
    # Operator kill switch. False accepts uploads without a malware verdict (e.g. while the
    # scanner is unreachable) and logs every skipped scan as ``malware_scan_skipped``. Extension,
    # size, content and archive checks still apply; only the malware verdict is waived.
    malware_scan_enabled: bool = True
    clamd_connect_timeout_seconds: float = 3.0
    clamd_scan_timeout_seconds: float = 30.0
    # External search. "auto" = a live provider if its key is set, else the labeled demo provider.
    search_provider: Literal["auto", "demo", "tavily", "serper"] = "auto"
    tavily_api_key: SecretStr | None = None
    serper_api_key: SecretStr | None = None
    # Free engine: the answer behind ``mode="free"`` and the fallback when no paid search key is
    # configured. Which engine that is:
    # * "auto"        - AI web discovery when an AI key is configured; otherwise DuckDuckGo's HTML
    #                   endpoint, and only in local/test. Staging/production get no free engine
    #                   rather than a scraper that is likely to be bot-blocked.
    # * "ai"          - AI web discovery only (an OpenAI-compatible endpoint already configured for
    #                   this deployment). No AI key = no free engine.
    # * "duckduckgo"  - the legacy HTML scraper. Explicit opt-in: it needs no account, but the
    #                   site can answer with a bot challenge, which is reported, never retried.
    search_free_enabled: bool = True
    search_free_engine: Literal["auto", "ai", "duckduckgo"] = "auto"
    # Model used for AI web discovery. Empty = AI_MODEL: one text model for the whole product.
    search_ai_model: str = ""
    # After an import is confirmed, run the ordinary discovery search for the products it created,
    # in the background, so the comparison screen has offers without anyone retyping names.
    search_auto_discover_on_import: bool = True
    search_auto_discover_max_products: int = 3  # one provider call per product: keep it bounded
    # Engine used when a request does not ask for one: "auto" = paid when a paid key is set,
    # otherwise free. "paid"/"free" pin one engine for everybody.
    search_default_mode: Literal["auto", "free", "paid"] = "auto"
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

    @field_validator("ai_key_encryption_key", "webauthn_rp_id", mode="before")
    @classmethod
    def _blank_optional_env(cls, value: object) -> object:
        """docker compose renders an unset optional variable as ``""``; treat that as absent.

        Without this, an unset ``AI_KEY_ENCRYPTION_KEY`` would fail Fernet validation and an
        unset ``WEBAUTHN_RP_ID`` would fail the host-name check, preventing API startup.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("ai_key_encryption_key")
    @classmethod
    def _valid_fernet_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        try:
            raw = base64.urlsafe_b64decode(value.get_secret_value().encode("ascii"))
        except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
            raise ValueError("AI_KEY_ENCRYPTION_KEY must be a URL-safe base64 Fernet key") from exc
        if len(raw) != 32:
            raise ValueError("AI_KEY_ENCRYPTION_KEY must decode to exactly 32 bytes")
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
        if not (1 <= self.search_auto_discover_max_products <= 10):
            raise ValueError("SEARCH_AUTO_DISCOVER_MAX_PRODUCTS must be between 1 and 10")
        return self

    @property
    def oidc_configured(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id)

    @property
    def ai_configured(self) -> bool:
        """A text model is usable. Never implies a vision model: images need ``ai_vision_model``."""
        return bool(self.ai_enabled and self.ai_api_key)

    @property
    def ai_vision_configured(self) -> bool:
        return bool(self.ai_configured and self.ai_vision_model)

    @property
    def passkey_rp_id(self) -> str | None:
        """Effective WebAuthn relying-party ID (a bare host name, never an origin)."""
        if self.webauthn_rp_id:
            return self.webauthn_rp_id.strip().lower().rstrip(".")
        host = urlsplit(self.web_base_url).hostname
        return host.lower() if host else None

    @property
    def passkey_origins(self) -> list[str]:
        """Origins the browser may assert from (exact match, no trailing slash)."""
        origins = {origin.rstrip("/") for origin in self.cors_origins if origin.strip()}
        origins.add(self.web_base_url.rstrip("/"))
        return sorted(origin for origin in origins if origin)

    @property
    def passkeys_configured(self) -> bool:
        """Passkeys need an RP ID and a secure browser context (https, or local/test)."""
        if not self.passkey_rp_id:
            return False
        if self.app_env in ("local", "test"):
            return True
        return all(origin.startswith("https://") for origin in self.passkey_origins)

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
        elif (
            self.oidc_issuer
            and not self.oidc_issuer.startswith("https://")
            and not self.oidc_allow_insecure_http
        ):
            raise ValueError("OIDC_ISSUER must use https (OIDC_ALLOW_INSECURE_HTTP for local)")
        if self.app_env in ("staging", "production") and not self.clamd_address:
            raise ValueError("CLAMD_ADDRESS (malware scanner) must be set in staging/production")
        if any(o.strip() in ("*", "null") for o in self.cors_origins):
            raise ValueError("CORS_ORIGINS must list explicit origins (credentials are allowed)")
        bad = {a for a in self.oidc_allowed_algorithms if not a.startswith(("RS", "ES", "PS"))}
        if bad or not self.oidc_allowed_algorithms:
            raise ValueError("OIDC_ALLOWED_ALGORITHMS must be asymmetric (RS*/ES*/PS*)")
        if not (1 <= self.session_ttl_hours <= self.session_absolute_hours <= 24 * 30):
            raise ValueError(
                "SESSION_TTL_HOURS must be between 1 and SESSION_ABSOLUTE_HOURS (<= 720)"
            )
        if not (60 <= self.passkey_challenge_ttl_seconds <= 900):
            raise ValueError("PASSKEY_CHALLENGE_TTL_SECONDS must be between 60 and 900")
        if self.webauthn_rp_id is not None:
            rp_id = self.webauthn_rp_id.strip().lower().rstrip(".")
            if not _RP_ID.fullmatch(rp_id) or ".." in rp_id:
                raise ValueError(
                    "WEBAUTHN_RP_ID must be a bare host name (no scheme, port or path)"
                )
            host = (urlsplit(self.web_base_url).hostname or "").lower()
            if host != rp_id and not host.endswith(f".{rp_id}"):
                raise ValueError("WEBAUTHN_RP_ID must be the web host or one of its parent domains")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # populated from the environment
