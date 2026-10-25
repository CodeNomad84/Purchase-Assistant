# Developer shortcuts. PYTHONPATH is cleared so stray ROS/system site-packages cannot leak in.
unexport PYTHONPATH
export PYTEST_DISABLE_PLUGIN_AUTOLOAD := 1
PY := .venv/bin/python

.PHONY: db migrate seed api web web-prod test lint typecheck check

db:            ## start local PostgreSQL (docker compose)
	docker compose up -d --wait db

migrate:       ## apply database migrations
	.venv/bin/alembic upgrade head

seed:          ## load fictional demo data (idempotent)
	$(PY) -m procurement.seed

api:           ## run the API on http://localhost:5000 (docs at /docs)
	.venv/bin/uvicorn procurement.api.main:app --reload --reload-dir src --port 5000

web:           ## run the frontend on http://localhost:3000
	# make runs a non-interactive sh, which has no nvm; select Node via nvm if npm is missing.
	@bash -c 'command -v npm >/dev/null || { . "$$HOME/.nvm/nvm.sh" && nvm use --silent default; }; cd frontend && npm run dev'

test:          ## backend tests (needs `make db`)
	$(PY) -m pytest -q -p asyncio

web-prod:      ## production build + server on :3000 (much faster navigation than `make web`; stop `make web` first - both use frontend/.next)
	@bash -c 'command -v npm >/dev/null || { . "$$HOME/.nvm/nvm.sh" && nvm use --silent default; }; cd frontend && npm run build && npm run start'

lint:
	.venv/bin/ruff check .

typecheck:
	.venv/bin/mypy

check: lint typecheck test
