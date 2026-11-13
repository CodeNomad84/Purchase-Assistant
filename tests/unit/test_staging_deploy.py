"""The staging stack renders its Dex config from .env.staging before Compose starts.

The renderer is operational glue, not application code, but a malformed config means the demo
identity provider cannot start (or, worse, trusts the wrong issuer). These tests exercise the
script the way `scripts/staging-up.sh` calls it: a dotenv file, the committed template, an output
path.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "staging" / "render-dex-config.py"
TEMPLATE = ROOT / "deploy" / "staging" / "dex.yaml.tmpl"
EXAMPLE = ROOT / ".env.staging.example"

DOMAIN = "demo.example.com"
SECRET = "unit-test-client-secret-0123456789"
ADMIN_HASH = "$2b$12$/eDeHGUj.NtzZN7uQmVmTOZe9mRUdP5u3lmGaC2WqsaEh0p2PKxAW"
SALES_HASH = "$2b$12$BWKmw/36UFIYThqFcbyhrOPxXSXpdZQrrtHEruRP/1MEWcuywg/0C"
PLACEHOLDERS = ("__STAGING_DOMAIN__", "__OIDC_CLIENT_SECRET__", "__DEX_ADMIN_HASH__",
                "__DEX_SALES_HASH__")


def _env_file(tmp_path: Path, *, drop: str | None = None, **overrides: str) -> Path:
    values = {
        "STAGING_DOMAIN": DOMAIN,
        "OIDC_CLIENT_SECRET": SECRET,
        "DEX_ADMIN_HASH": ADMIN_HASH,
        "DEX_SALES_HASH": SALES_HASH,
    }
    values.update(overrides)
    if drop is not None:
        del values[drop]
    lines = ["# values for one test run"]
    for key, value in values.items():
        # The deploy documentation requires single-quoted bcrypt hashes, so keep that shape here.
        lines.append(f"{key}='{value}'")
    path = tmp_path / ".env.staging"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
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


def test_renders_a_complete_dex_config(tmp_path: Path) -> None:
    output = tmp_path / "dex.generated.yaml"
    result = _render(_env_file(tmp_path), output)

    assert result.returncode == 0, result.stderr
    rendered = output.read_text(encoding="utf-8")
    assert rendered.count(f"https://{DOMAIN}") == 3  # issuer, callback, post-logout
    assert SECRET in rendered
    assert ADMIN_HASH in rendered and SALES_HASH in rendered
    assert not [p for p in PLACEHOLDERS if p in rendered]
    assert output.stat().st_mode & 0o777 == 0o644  # Dex runs unprivileged and must read it


def test_the_committed_example_is_renderable(tmp_path: Path) -> None:
    output = tmp_path / "dex.generated.yaml"
    result = _render(EXAMPLE, output)

    assert result.returncode == 0, result.stderr
    assert "issuer: https://staging.example.com/dex" in output.read_text(encoding="utf-8")


def test_double_quotes_and_comments_are_stripped(tmp_path: Path) -> None:
    env_file = tmp_path / ".env.staging"
    env_file.write_text(
        "\n".join(
            [
                "# leading comment",
                f'STAGING_DOMAIN="{DOMAIN}"',
                f"OIDC_CLIENT_SECRET='{SECRET}'",
                f"DEX_ADMIN_HASH='{ADMIN_HASH}'",
                f"DEX_SALES_HASH='{SALES_HASH}'",
                "",
            ]
        ),
        encoding="utf-8",
    )
    output = tmp_path / "dex.generated.yaml"
    result = _render(env_file, output)

    assert result.returncode == 0, result.stderr
    assert f"issuer: https://{DOMAIN}/dex" in output.read_text(encoding="utf-8")


def test_a_domain_with_a_scheme_is_refused(tmp_path: Path) -> None:
    result = _render(
        _env_file(tmp_path, STAGING_DOMAIN=f"https://{DOMAIN}"), tmp_path / "dex.generated.yaml"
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


def test_a_non_bcrypt_password_hash_is_refused(tmp_path: Path) -> None:
    result = _render(
        _env_file(tmp_path, DEX_SALES_HASH="demo-password"), tmp_path / "dex.generated.yaml"
    )

    assert result.returncode == 2
    assert "DEX_SALES_HASH" in result.stderr and "bcrypt" in result.stderr


def test_a_missing_value_is_named(tmp_path: Path) -> None:
    result = _render(
        _env_file(tmp_path, drop="DEX_ADMIN_HASH"), tmp_path / "dex.generated.yaml"
    )

    assert result.returncode == 2
    assert "missing values" in result.stderr and "DEX_ADMIN_HASH" in result.stderr
