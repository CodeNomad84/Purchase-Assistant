#!/usr/bin/env python3
"""Render deploy/staging/dex.yaml.tmpl from a dotenv file.

Compose is deliberately not used for this: the Dex config lives on a read-only bind mount and must
exist before the stack starts. The output contains the OIDC client secret, hence mode 0644 (the
container's non-root user must read it) while the source .env.staging stays 0600.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

DOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
SECRET_RE = re.compile(r"^[A-Za-z0-9._~-]{16,}$")
BCRYPT_RE = re.compile(r"^\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}$")

PLACEHOLDERS = {
    "STAGING_DOMAIN": "__STAGING_DOMAIN__",
    "OIDC_CLIENT_SECRET": "__OIDC_CLIENT_SECRET__",
    "DEX_ADMIN_HASH": "__DEX_ADMIN_HASH__",
    "DEX_SALES_HASH": "__DEX_SALES_HASH__",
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

    domain = values["STAGING_DOMAIN"]
    if not DOMAIN_RE.match(domain) or ".." in domain:
        parser.error("STAGING_DOMAIN must be a bare hostname (no scheme, port or trailing slash)")
    if not SECRET_RE.match(values["OIDC_CLIENT_SECRET"]):
        parser.error("OIDC_CLIENT_SECRET must be at least 16 chars of [A-Za-z0-9._~-]")
    for key in ("DEX_ADMIN_HASH", "DEX_SALES_HASH"):
        if not BCRYPT_RE.match(values[key]):
            parser.error(f"{key} is not a bcrypt hash (use: caddy hash-password --plaintext '...')")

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
