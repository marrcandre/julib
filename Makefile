.PHONY: setup db migrate backend frontend check test e2e
setup:
	uv sync --project backend --frozen
	npm ci --prefix frontend

db:
	docker compose up -d --wait db

migrate:
	@if [ -n "$$MIGRATION_DATABASE_URL" ]; then DATABASE_URL="$$MIGRATION_DATABASE_URL" uv run --project backend python backend/manage.py migrate; else uv run --project backend python backend/manage.py migrate; fi

backend:
	uv run --project backend python backend/manage.py runserver 127.0.0.1:8000

frontend:
	npm run dev --prefix frontend

check:
	uv run --directory backend ruff check .
	uv run --directory backend ruff format --check .
	uv run --directory backend mypy library config
	uv run --project backend python backend/manage.py check
	uv run --project backend python backend/manage.py makemigrations --check --dry-run
	uv run --project backend pytest -q
	npm test --prefix frontend
	npm run build --prefix frontend

test:
	uv run --project backend pytest
	npm test --prefix frontend

e2e:
	bash scripts/e2e.sh

schema:
	mkdir -p .superpowers
	uv run --project backend python scripts/export_schema.py > .superpowers/openapi.json
	npx --prefix frontend openapi-typescript .superpowers/openapi.json -o frontend/src/generated/schema.d.ts

# Remove DSNs exportadas no shell antes de carregar a configuração local.
LOCAL_UV = env -u DATABASE_URL -u MIGRATION_DATABASE_URL -u DEBUG uv run --env-file .env --env-file .env.local --project backend

.PHONY: backend-local migrate-local bootstrap-local check-local e2e-local
backend-local:
	$(LOCAL_UV) python backend/manage.py runserver 127.0.0.1:8000

migrate-local:
	$(LOCAL_UV) python backend/manage.py migrate

bootstrap-local:
	$(LOCAL_UV) python backend/manage.py bootstrap_library

check-local:
	$(LOCAL_UV) make check

e2e-local:
	DATABASE_URL=postgresql://julib:julib-local-only@127.0.0.1:5432/julib_e2e $(MAKE) e2e

# Sandboxed commands load only .env.sandbox and discard inherited provider/database DSNs.
SANDBOX_ENV = env -u DATABASE_URL -u MIGRATION_DATABASE_URL -u SUPABASE_DB_URL -u SUPABASE_URL -u SUPABASE_ANON_KEY -u SUPABASE_SERVICE_ROLE_KEY -u SUPABASE_ACCESS_TOKEN -u CLOUDINARY_URL -u CLOUDINARY_CLOUD_NAME -u CLOUDINARY_API_KEY -u CLOUDINARY_API_SECRET -u GOOGLE_CLIENT_ID -u GOOGLE_CLIENT_SECRET -u GOOGLE_BOOKS_API_KEY -u ALLOWED_EMAILS -u ADMIN_EMAIL -u SECRET_KEY -u APP_ORIGIN -u ALLOWED_HOSTS -u CSRF_TRUSTED_ORIGINS -u DEBUG -u SANDBOX_MODE -u E2E_API_URL -u PGHOSTADDR -u PGSERVICE -u PGSERVICEFILE -u PGPASSFILE -u PGHOST -u PGPORT -u PGDATABASE -u PGUSER -u PGPASSWORD -u PGOPTIONS -u PGTARGETSESSIONATTRS uv run --env-file .env.sandbox --project backend

.PHONY: sandbox-clone guard-sandbox migrate-sandbox check-sandbox backend-sandbox frontend-sandbox enrich-sandbox enrich-sandbox-csv
sandbox-clone:
	@test -f .env.sandbox || (echo 'Crie .env.sandbox a partir de .env.sandbox.example e configure DSNs locais.' >&2; exit 1)
	$(SANDBOX_ENV) python scripts/clone_sandbox.py

guard-sandbox:
	$(SANDBOX_ENV) python backend/manage.py guard_sandbox

migrate-sandbox:
	$(SANDBOX_ENV) python backend/manage.py migrate_sandbox

check-sandbox:
	$(SANDBOX_ENV) python backend/manage.py check_sandbox

backend-sandbox:
	$(SANDBOX_ENV) python backend/manage.py guard_sandbox
	$(SANDBOX_ENV) python backend/manage.py runserver 127.0.0.1:8001

frontend-sandbox:
	@env -u E2E_API_URL JULIB_MODE=sandbox npm run dev --prefix frontend -- --host 127.0.0.1 --port 5174 --strictPort

ENRICH_LIBRARY ?=
ENRICH_LIMIT ?= 10
ENRICH_DELAY ?= 1.1
ENRICH_HOST_DELAY ?= 1.0
ENRICH_429_COOLDOWN ?= 30.0
ENRICH_BOOK_IDS ?=
enrich-sandbox:
	@test -n "$(ENRICH_LIBRARY)" || (echo 'Informe ENRICH_LIBRARY=<id>.' >&2; exit 1)
	@test -f .env.sandbox || (echo 'Arquivo .env.sandbox não encontrado.' >&2; exit 1)
	@set -eu; umask 077; report_dir="$$HOME/.local/share/julib/sandbox-reports/$$(date +%Y%m%d-%H%M%S)-$$$$"; mkdir -p "$$report_dir"; chmod 700 "$$report_dir"; \
	  $(SANDBOX_ENV) python backend/manage.py guard_sandbox; \
	  $(SANDBOX_ENV) python backend/manage.py enrich_books --library "$(ENRICH_LIBRARY)" --limit "$(ENRICH_LIMIT)" --delay "$(ENRICH_DELAY)" --host-delay "$(ENRICH_HOST_DELAY)" --host-429-cooldown "$(ENRICH_429_COOLDOWN)" --book-ids "$(ENRICH_BOOK_IDS)" --report-format json --report-file "$$report_dir/enrichment.json"; \
	  python scripts/enrichment_report_csv.py "$$report_dir/enrichment.json" "$$report_dir/enrichment.csv"
