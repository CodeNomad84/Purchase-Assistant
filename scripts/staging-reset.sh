#!/usr/bin/env bash
# DESTRUCTIVE: drop the staging database schema and rebuild the demo data.
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_staging.sh"

require_env_file

if [[ "${CONFIRM_RESET:-}" != "wipe-staging" ]]; then
    cat <<'EOF' >&2
This deletes ALL staging data (database schema and, optionally, uploaded files).
Re-run with:

    CONFIRM_RESET=wipe-staging ./scripts/staging-reset.sh

Add RESET_UPLOADS=yes to also delete uploaded files.
EOF
    exit 1
fi

compose stop api frontend caddy

compose up -d postgres
compose exec -T postgres sh -c \
    'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"'

if [[ "${RESET_UPLOADS:-}" == "yes" ]]; then
    compose run --rm --no-deps --entrypoint sh api -c 'rm -rf /app/var/uploads/*'
fi

# The API entrypoint runs `alembic upgrade head` before uvicorn starts.
compose up -d api
wait_for_api

compose exec -T api python -m procurement.seed.staging

compose up -d frontend caddy
echo "Staging data reset and reseeded."
