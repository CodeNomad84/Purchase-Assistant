#!/usr/bin/env bash
# Create the demo organization and the two Dex-backed demo identities. Idempotent.
set -euo pipefail

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_staging.sh"

require_env_file

compose up -d postgres api
wait_for_api

# `docker compose exec` bypasses the image entrypoint, so upgrade explicitly before seeding.
compose exec -T api alembic upgrade head
compose exec -T api python -m procurement.seed.staging

cat <<'EOF'

Demo data ready.
  admin@demo.example  (Organization Admin)
  sales@demo.example  (Sales Manager)
Passwords are the plaintext values hashed in .env.staging (default: DemoStaging2026).
EOF
