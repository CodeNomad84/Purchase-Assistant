#!/bin/sh
# Apply migrations before starting whatever command Compose (or the operator) supplied.
# `docker compose run --rm api python -m procurement.seed.staging` therefore migrates first too.
set -eu

alembic upgrade head

if [ "$#" -eq 0 ]; then
    set -- uvicorn procurement.api.main:app --host 0.0.0.0 --port 8000 --proxy-headers
fi

exec "$@"
