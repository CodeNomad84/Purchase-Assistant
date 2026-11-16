#!/usr/bin/env bash
# Shared helpers for the production scripts. Source, do not execute.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PRODUCTION_ENV_FILE:-$ROOT_DIR/.env.production}"
COMPOSE_FILE="$ROOT_DIR/docker-compose.prod.yml"

compose() {
    docker compose \
        --project-name procurement-production \
        --env-file "$ENV_FILE" \
        --file "$COMPOSE_FILE" \
        "$@"
}

require_env_file() {
    if [[ ! -f "$ENV_FILE" ]]; then
        echo "Missing $ENV_FILE." >&2
        echo "Copy .env.production.example to .env.production and fill it in." >&2
        exit 1
    fi
    if grep -Eq '^[^#]*change-me' "$ENV_FILE"; then
        echo "$ENV_FILE still contains change-me placeholders; replace them first." >&2
        exit 1
    fi
    if grep -q '^PRODUCTION_DOMAIN=app\.example\.com$' "$ENV_FILE"; then
        echo "$ENV_FILE still uses the example hostname; set PRODUCTION_DOMAIN." >&2
        exit 1
    fi
}

env_value() {
    sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d "'\""
}

wait_for_api() {
    local attempts="${1:-90}"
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
        compose logs --tail=80 api migrate >&2 || true
        exit 1
    fi
}

wait_for_dex() {
    local attempts="${1:-30}"
    local ready=0
    for _ in $(seq 1 "$attempts"); do
        if compose exec -T dex wget -q -O /dev/null http://127.0.0.1:5556/dex/healthz \
            >/dev/null 2>&1; then
            ready=1
            break
        fi
        sleep 2
    done
    if [[ "$ready" -ne 1 ]]; then
        echo "Dex did not become ready; recent logs:" >&2
        compose logs --tail=80 dex dex-db >&2 || true
        exit 1
    fi
}
