#!/usr/bin/env bash
# Render the Dex config and start (or update) the production stack.
# Safe to re-run after pulling new code; the migrate service runs before the API starts.
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_production.sh"

require_env_file

# Dex reads a read-only mount, and the rendered file contains the OIDC client secret and the Dex
# database password. Render it before Compose starts any container.
python3 "$ROOT_DIR/deploy/production/render-dex-config.py" \
    --env-file "$ENV_FILE" \
    --template "$ROOT_DIR/deploy/production/dex.yaml.tmpl" \
    --output "$ROOT_DIR/deploy/production/dex.generated.yaml"

compose up -d --build
wait_for_api 90
compose ps

cat <<EOF

Production stack is running.
  Application: https://$(env_value PRODUCTION_DOMAIN)/

First boot downloads ClamAV signatures (several minutes); uploads fail closed until clamd is ready.
Create the first platform administrator with:
  ./scripts/production-bootstrap-admin.sh admin@example.com
EOF
