"""Configuration defaults and the empty-variable behaviour docker compose relies on."""

import pytest
from pydantic import ValidationError

from procurement.core.config import Settings

DATABASE_URL = "postgresql+asyncpg://procurement:test@localhost:5432/procurement"


def settings(**overrides: object) -> Settings:
    return Settings(database_url=DATABASE_URL, _env_file=None, **overrides)  # type: ignore[arg-type]


def test_sessions_default_to_a_24h_sliding_window_with_a_weekly_ceiling() -> None:
    cfg = settings()
    assert (cfg.session_ttl_hours, cfg.session_absolute_hours) == (24, 168)


def test_the_idle_window_cannot_exceed_the_absolute_ceiling() -> None:
    with pytest.raises(ValidationError):
        settings(session_ttl_hours=48, session_absolute_hours=24)
    with pytest.raises(ValidationError):
        settings(session_absolute_hours=24 * 31)


def test_blank_optional_compose_variables_are_treated_as_absent() -> None:
    cfg = settings(webauthn_rp_id="", ai_key_encryption_key="", tavily_api_key="")
    assert cfg.webauthn_rp_id is None
    assert cfg.ai_key_encryption_key is None
    assert cfg.tavily_api_key is None or not cfg.tavily_api_key.get_secret_value()
    assert cfg.passkey_rp_id == "localhost"
    assert cfg.passkeys_configured is True  # local development may use localhost
