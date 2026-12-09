"""Unit tests for AI allowance resolution, BYOK decryption, and token metering.

No database is involved: a fake async session returns the organization row and monthly total that
``resolve`` asks for. The network is never touched - a BYOK key that cannot be decrypted and an
exhausted platform allowance must be reported as reasons, never guessed around.
"""

import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from cryptography.fernet import Fernet

from procurement.core.config import Settings
from procurement.legacy.models import FileKind, ParseOptions
from procurement.models import Organization
from procurement.services.ai import metering
from procurement.services.imports import detect

DB_URL = "postgresql+asyncpg://user:pass@localhost:5432/tradeflow"
KEY = Fernet.generate_key().decode("ascii")
ORG_ID = uuid.uuid4()


def settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {"database_url": DB_URL, "ai_enabled": True, "ai_api_key": None}
    return Settings(_env_file=None, **{**base, **overrides})


def org(**overrides: Any) -> Organization:
    values: dict[str, Any] = {
        "name": "Acme",
        "slug": "acme",
        "ai_monthly_token_quota": None,
        "ai_byok_enabled": False,
    }
    return Organization(**{**values, **overrides})


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one(self) -> Any:
        return self._value

    def scalar_one_or_none(self) -> Any:
        return self._value


class _Session:
    """Returns queued results in call order; records how many statements were issued."""

    def __init__(self, *values: Any) -> None:
        self._values = list(values)
        self.calls = 0

    async def execute(self, statement: Any) -> _Result:
        self.calls += 1
        return _Result(self._values.pop(0))


async def test_platform_quota_exhaustion_is_reported_not_silently_skipped() -> None:
    session = _Session(org(ai_monthly_token_quota=100), 100)
    result = await metering.resolve(
        session, settings(ai_api_key="platform-key"), ORG_ID  # type: ignore[arg-type]
    )
    assert result.runtime is None
    assert result.reason is not None and "allowance is used up" in result.reason
    assert session.calls == 2


async def test_byok_organization_is_not_blocked_by_the_platform_quota() -> None:
    encrypted = metering.encrypt_key(settings(ai_key_encryption_key=KEY), "org-key")
    session = _Session(
        org(
            ai_byok_enabled=True,
            ai_byok_api_key_encrypted=encrypted,
            ai_byok_model="gpt-4o-mini",
            ai_monthly_token_quota=1,
        )
    )
    result = await metering.resolve(
        session,
        settings(ai_api_key="platform-key", ai_key_encryption_key=KEY),
        ORG_ID,  # type: ignore[arg-type]
    )
    assert result.runtime is not None
    assert result.runtime.key_source == "byok"
    assert result.runtime.api_key == "org-key"
    assert result.runtime.vision_model == "gpt-4o-mini"
    assert session.calls == 1  # usage is never summed for BYOK


async def test_undecryptable_byok_key_reports_a_safe_reason() -> None:
    session = _Session(org(ai_byok_enabled=True, ai_byok_api_key_encrypted="not-a-token"))
    result = await metering.resolve(
        session, settings(ai_key_encryption_key=KEY), ORG_ID  # type: ignore[arg-type]
    )
    assert result.runtime is None
    assert result.reason is not None
    assert "cannot be decrypted" in result.reason
    assert "not-a-token" not in result.reason


class _Response:
    status_code = 200

    def json(self) -> Any:
        return {
            "choices": [{"message": {"content": "this is not the JSON schema"}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
        }


class _Client:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "_Client":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def post(self, *args: Any, **kwargs: Any) -> _Response:
        return _Response()


async def test_schema_failure_still_reports_token_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(detect.httpx, "AsyncClient", _Client)
    runtime = metering.AiRuntime(
        api_base="https://example.invalid/v1",
        api_key="k",
        text_model="gpt-4o-mini",
        vision_model="",
        key_source="platform",
    )
    usage: list[metering.AiUsage] = []
    with pytest.raises(detect.AiUnavailable, match="did not match the schema"):
        await detect._ai_read(
            settings(), runtime, kind=FileKind.PDF, text="a table", usage_out=usage
        )
    assert usage == [metering.AiUsage(11, 4, 15)]


class _Meter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, metering.AiUsage | None]] = []

    def record(
        self, operation: str, runtime: metering.AiRuntime, model: str, usage: metering.AiUsage | None
    ) -> None:
        self.calls.append((operation, runtime.key_source, model, usage))


async def test_failed_reply_is_recorded_through_the_meter(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_read(
        _settings: Settings,
        _runtime: metering.AiRuntime,
        *,
        kind: FileKind,
        text: str,
        images: Sequence[bytes] = (),
        usage_out: list[metering.AiUsage] | None = None,
    ) -> detect.AiReading:
        if usage_out is not None:
            usage_out.append(metering.AiUsage(7, 2, 9))
        raise detect.AiUnavailable("reply did not match the schema: 1 problem(s)")

    monkeypatch.setattr(detect, "_ai_read", fake_read)
    runtime = metering.AiRuntime(
        api_base="https://example.invalid/v1",
        api_key="k",
        text_model="gpt-4o-mini",
        vision_model="",
        key_source="platform",
    )
    meter = _Meter()
    data = detect.DetectionInput(
        filename="quote.csv",
        kind=FileKind.CSV,
        sha256="c" * 64,
        size_bytes=10,
        options=ParseOptions(),
    )
    reading, trace = await detect._read_with_model(
        data, settings(), detect.Reading(text="x"), runtime, meter  # type: ignore[arg-type]
    )
    assert trace.outcome == "unavailable"
    assert reading.text == "x"
    assert meter.calls == [
        ("import_detect", "platform", "gpt-4o-mini", metering.AiUsage(7, 2, 9))
    ]



def test_api_base_is_normalized_to_a_single_chat_completions_path() -> None:
    expected = "https://api.gapgpt.app/v1/chat/completions"
    for raw in (
        "https://api.gapgpt.app",
        "https://api.gapgpt.app/",
        "https://api.gapgpt.app/v1",
        "https://api.gapgpt.app/v1/",
        "https://api.gapgpt.app/chat/completions",
        "https://api.gapgpt.app/v1/chat/completions",
        "https://api.gapgpt.app/v1/chat/completions/",
    ):
        assert metering.chat_completions_url(raw) == expected


def test_api_base_keeps_an_explicit_version_segment_instead_of_doubling_it() -> None:
    assert metering.chat_completions_url("https://example.com/v2") == (
        "https://example.com/v2/chat/completions"
    )
    assert metering.chat_completions_url("https://example.com/v1beta/") == (
        "https://example.com/v1beta/chat/completions"
    )


def test_parse_usage_rejects_malformed_counts() -> None:
    assert metering.parse_usage({"usage": {"prompt_tokens": 2, "completion_tokens": 3}}) == (
        metering.AiUsage(2, 3, 5)
    )
    assert metering.parse_usage({"usage": {"prompt_tokens": True, "completion_tokens": 3}}) is None
    assert metering.parse_usage({"usage": {"prompt_tokens": -1, "completion_tokens": 3}}) is None
    assert metering.parse_usage({"usage": None}) is None
    assert metering.parse_usage([]) is None
