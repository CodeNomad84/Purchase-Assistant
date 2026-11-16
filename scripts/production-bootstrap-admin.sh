#!/usr/bin/env bash
# Create the first platform administrator (or reset a platform administrator's local password) in a
# running production stack. Prints the generated password ONCE; record it before clearing scrollback.
#
#   ./scripts/production-bootstrap-admin.sh admin@example.com ["Admin Name"]
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_production.sh"

require_env_file

EMAIL="${1:-}"
if [[ -z "$EMAIL" ]]; then
    echo "Usage: $0 <email> [display-name]" >&2
    exit 2
fi
DISPLAY_NAME="${2:-Platform Administrator}"

wait_for_api 30
wait_for_dex 30

compose exec -T api python -m procurement.platform_cli grant "$EMAIL" \
    --display-name "$DISPLAY_NAME"
compose exec -T api python -m procurement.platform_cli set-password "$EMAIL" --generate

cat <<EOF

The password above is shown once and stored only as a bcrypt hash in Dex.
Sign in at https://$(env_value PRODUCTION_DOMAIN)/ with $EMAIL.
EOF
