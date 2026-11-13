#!/usr/bin/env bash
# Build and start the staging stack. Safe to re-run after pulling new code.
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_staging.sh"

require_env_file

# Dex reads its config from a read-only mount, and the file contains the OIDC client secret.
python3 "$ROOT_DIR/deploy/staging/render-dex-config.py" \
    --env-file "$ENV_FILE" \
    --template "$ROOT_DIR/deploy/staging/dex.yaml.tmpl" \
    --output "$ROOT_DIR/deploy/staging/dex.generated.yaml"

compose up -d --build
compose ps

cat <<EOF

Staging stack is starting.
  Application: https://$(env_value STAGING_DOMAIN)/
  OIDC issuer: https://$(env_value STAGING_DOMAIN)/dex

First boot downloads ClamAV signatures (several minutes). Uploads fail closed until clamd is ready.
Seed demo data with: ./scripts/staging-seed.sh
EOF
