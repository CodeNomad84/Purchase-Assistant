#!/usr/bin/env bash
# Shared helpers for the staging scripts. Source, do not execute.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${STAGING_ENV_FILE:-$ROOT_DIR/.env.staging}"
COMPOSE_FILE="$ROOT_DIR/docker-compose.staging.yml"

compose() {
    docker compose \
        --project-name procurement-staging \
        --env-file "$ENV_FILE" \
        --file "$COMPOSE_FILE" \
        "$@"
}

require_env_file() {
    if [[ ! -f "$ENV_FILE" ]]; then
        echo "Missing $ENV_FILE." >&2
        echo "Copy .env.staging.example to .env.staging and fill it in." >&2
        exit 1
    fi
    if grep -Eq '^[^#]*change-me' "$ENV_FILE"; then
        echo "$ENV_FILE still contains change-me placeholders; replace them first." >&2
        exit 1
    fi
    if grep -q '^STAGING_DOMAIN=staging\.example\.com$' "$ENV_FILE"; then
        echo "$ENV_FILE still uses the example hostname; set STAGING_DOMAIN." >&2
        exit 1
    fi
}

env_value() {
    sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d "'\""
}

wait_for_api() {
    local attempts="${1:-60}"
    local ready=0
    for _ in $(seq 1 "$attempts"); do
        if compose exec -T api python -c \
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/db', timeout=3)" \
            >/dev/null 2>&1; then
            ready=1
            break
        fi
        sleep 2
    done
    if [[ "$ready" -ne 1 ]]; then
        echo "API did not become ready; recent logs:" >&2
        compose logs --tail=80 api >&2 || true
        exit 1
    fi
}
