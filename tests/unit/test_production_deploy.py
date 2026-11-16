"""The production stack renders its Dex config from .env.production before Compose starts.

Dex rejects an unknown ``connectors[].type`` at startup, so these tests pin the shape that the
production template must keep: the built-in password database, Postgres storage, and no external
or static identities.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "production" / "render-dex-config.py"
TEMPLATE = ROOT / "deploy" / "production" / "dex.yaml.tmpl"
EXAMPLE = ROOT / ".env.production.example"

DOMAIN = "app.example.com"
SECRET = "unit-test-client-secret-0123456789"


def _env_file(tmp_path: Path, *, drop: str | None = None, **overrides: str) -> Path:
    values = {
        "PRODUCTION_DOMAIN": DOMAIN,
        "DEX_DB_NAME": "dex",
        "DEX_DB_USER": "dex",
        "DEX_DB_PASSWORD": "unit-test-dex-db-password",
        "OIDC_CLIENT_SECRET": SECRET,
    }
    values.update(overrides)
    if drop is not None:
        del values[drop]
    path = tmp_path / ".env.production"
    path.write_text(
        "\n".join(f"{key}='{value}'" for key, value in values.items()) + "\n", encoding="utf-8"
    )
    return path


def _render(
    env_file: Path, output: Path, template: Path = TEMPLATE
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--env-file",
            str(env_file),
            "--template",
            str(template),
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_committed_example_renders_a_builtin_password_database(tmp_path: Path) -> None:
    output = tmp_path / "dex.generated.yaml"
    result = _render(EXAMPLE, output)

    assert result.returncode == 0, result.stderr
    rendered = output.read_text(encoding="utf-8")
    assert "issuer: https://app.example.com/dex" in rendered
    assert "host: dex-db" in rendered and "database: dex" in rendered
    assert "enablePasswordDB: true" in rendered
    # `type: local` is not a Dex connector: the built-in password DB is enabled by the flag above.
    assert "connectors:" not in rendered
    assert "staticPasswords:" not in rendered
    assert output.stat().st_mode & 0o777 == 0o644  # the unprivileged Dex user must read it


def test_rendered_values_include_the_client_secret_and_database_password(tmp_path: Path) -> None:
    output = tmp_path / "dex.generated.yaml"
    result = _render(_env_file(tmp_path), output)

    assert result.returncode == 0, result.stderr
    rendered = output.read_text(encoding="utf-8")
    assert SECRET in rendered
    assert "unit-test-dex-db-password" in rendered
    assert "https://app.example.com/api/v1/auth/callback" in rendered
    assert "https://app.example.com/" in rendered


def test_a_domain_with_a_scheme_is_refused(tmp_path: Path) -> None:
    result = _render(
        _env_file(tmp_path, PRODUCTION_DOMAIN=f"https://{DOMAIN}"),
        tmp_path / "dex.generated.yaml",
    )

    assert result.returncode == 2
    assert "bare hostname" in result.stderr
    assert not (tmp_path / "dex.generated.yaml").exists()


def test_a_short_client_secret_is_refused(tmp_path: Path) -> None:
    result = _render(
        _env_file(tmp_path, OIDC_CLIENT_SECRET="too-short"), tmp_path / "dex.generated.yaml"
    )

    assert result.returncode == 2
    assert "OIDC_CLIENT_SECRET" in result.stderr


def test_a_password_that_cannot_go_in_a_url_is_refused(tmp_path: Path) -> None:
    result = _render(
        _env_file(tmp_path, DEX_DB_PASSWORD="has spaces/and@symbols"),
        tmp_path / "dex.generated.yaml",
    )

    assert result.returncode == 2
    assert "DEX_DB_PASSWORD" in result.stderr and "URL-safe" in result.stderr


def test_a_missing_value_is_named(tmp_path: Path) -> None:
    result = _render(_env_file(tmp_path, drop="DEX_DB_PASSWORD"), tmp_path / "dex.generated.yaml")

    assert result.returncode == 2
    assert "missing values" in result.stderr and "DEX_DB_PASSWORD" in result.stderr
