#!/usr/bin/env python3
"""Render deploy/production/dex.yaml.tmpl from .env.production.

Compose is deliberately not used: the Dex config is bind-mounted read-only and must exist before the
stack starts. The rendered file contains the OIDC client secret and the Dex database password, so it
is written 0644 (the Dex container's non-root user must read it) while .env.production stays 0600.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

DOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
SECRET_RE = re.compile(r"^[A-Za-z0-9._~-]{16,}$")
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
# URL-safe characters only: the same password is embedded in DEX_PASSWORD_DB_URL in Compose.
DB_PASSWORD_RE = re.compile(r"^[A-Za-z0-9._~-]{16,}$")

PLACEHOLDERS = {
    "PRODUCTION_DOMAIN": "__PRODUCTION_DOMAIN__",
    "DEX_DB_NAME": "__DEX_DB_NAME__",
    "DEX_DB_USER": "__DEX_DB_USER__",
    "DEX_DB_PASSWORD": "__DEX_DB_PASSWORD__",
    "OIDC_CLIENT_SECRET": "__OIDC_CLIENT_SECRET__",
}


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--template", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    if not args.env_file.is_file():
        parser.error(f"env file not found: {args.env_file}")
    values = read_env(args.env_file)

    missing = [key for key in PLACEHOLDERS if not values.get(key)]
    if missing:
        parser.error(f"missing values in {args.env_file}: {', '.join(missing)}")

    domain = values["PRODUCTION_DOMAIN"]
    if not DOMAIN_RE.match(domain) or ".." in domain:
        parser.error(
            "PRODUCTION_DOMAIN must be a bare hostname (no scheme, port or trailing slash)"
        )
    if not SECRET_RE.match(values["OIDC_CLIENT_SECRET"]):
        parser.error("OIDC_CLIENT_SECRET must be at least 16 chars of [A-Za-z0-9._~-]")
    if not DB_PASSWORD_RE.match(values["DEX_DB_PASSWORD"]):
        parser.error("DEX_DB_PASSWORD must be at least 16 URL-safe chars ([A-Za-z0-9._~-])")
    for key in ("DEX_DB_NAME", "DEX_DB_USER"):
        if not IDENTIFIER_RE.match(values[key]):
            parser.error(f"{key} must be a simple SQL identifier")

    rendered = args.template.read_text(encoding="utf-8")
    for key, placeholder in PLACEHOLDERS.items():
        rendered = rendered.replace(placeholder, values[key])
    remaining = [placeholder for placeholder in PLACEHOLDERS.values() if placeholder in rendered]
    if remaining:
        parser.error(f"template still contains placeholders: {', '.join(remaining)}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    os.chmod(args.output, 0o644)
    print(f"rendered {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
