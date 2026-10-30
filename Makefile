# =============================================================================
# Clarios Energy - developer entry point
#
# Every developer and CI action goes through this file. `make check` is THE
# quality gate: if it is green locally, CI will be green too.
#
# Windows note: GNU Make defaults to cmd.exe, which cannot run these recipes, so
# Git Bash is selected below. It is located through `git --exec-path` rather than
# by name, which means `make` behaves identically from PowerShell, cmd and Git
# Bash, and no PATH changes are needed.
# =============================================================================

ifeq ($(OS),Windows_NT)
# `bash.exe` alone is ambiguous here: resolved through the Windows PATH it can
# find C:\Windows\System32\bash.exe, the WSL launcher, which carries docker but
# not uv - so `make up` would succeed while every quality gate died with
# "uv: command not found". Derive Git Bash from git's own install location so
# the same shell is used from PowerShell, cmd and Git Bash alike.
GIT_BASH := $(abspath $(shell git --exec-path)/../../../bin/bash.exe)
SHELL := $(if $(wildcard $(GIT_BASH)),$(GIT_BASH),bash.exe)
# MSYS rewrites values that look like POSIX paths when it hands them to a native
# Windows binary, so an exported DASH_URL_BASE_PATHNAME=/ reaches docker as
# `D:/git/Git/` and Dash rejects it. These switches turn that rewriting off.
export MSYS_NO_PATHCONV := 1
export MSYS2_ARG_CONV_EXCL := *
export MSYS2_ENV_CONV_EXCL := *
else
SHELL := /bin/bash
endif
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

# Load .env so database credentials and ports are available to recipes.
ifneq (,$(wildcard ./.env))
include .env
export
endif

UV := uv
DC := docker compose
PY := $(UV) run
NPM := npm --prefix frontend

# Alembic needs a reachable database. The compose stack deliberately publishes
# no database port (only Caddy publishes ports), so migrations run *inside* the
# api container. In CI the database is a service container on localhost, so
# Alembic runs directly on the host. Override with `make db-upgrade RUNNER=host`.
RUNNER ?= $(if $(filter true,$(CI)),host,compose)
ifeq ($(RUNNER),host)
ALEMBIC := $(PY) alembic -c pyproject.toml
else
ALEMBIC := $(DC) run --rm --no-deps api alembic -c pyproject.toml
endif

# The EQUS commands run the same way: inside the api container by default, on
# the host with RUNNER=host. The workbooks are not part of the image, so their
# directory is mounted for the commands that read them - read-only, because the
# loader must never modify a source file. Override with
# `make equs-load EQUS_DIR=/some/other/dir`. On the host, ENERGY can name another
# interpreter, for example ENERGY="python -m energy".
EQUS_DIR ?= $(CURDIR)/data/raw_excels
ifeq ($(RUNNER),host)
ENERGY ?= $(PY) energy
EQUS_REPORT ?= $(PY) equs-report
ENERGY_EXCELS = $(ENERGY)
EXCELS_DIR = $(EQUS_DIR)
else
ENERGY ?= $(DC) run --rm --no-deps api energy
EQUS_REPORT ?= $(DC) run --rm --no-deps -T api equs-report
ENERGY_EXCELS = $(DC) run --rm --no-deps -v "$(EQUS_DIR):/app/data/raw_excels:ro" api energy
EXCELS_DIR = /app/data/raw_excels
endif

.PHONY: help install up down logs restart format format-check lint typecheck \
        security test test-unit test-integration check db-upgrade db-downgrade \
        db-revision db-reset seed equs-load equs-silver refresh refresh-all resumen \
        close report powerbi powerbi-down frontend-install frontend-check \
        frontend-format frontend-dev chat-ui models-train models-show \
        models-bayes-train models-bayes-show clean

# -----------------------------------------------------------------------------
# Meta
# -----------------------------------------------------------------------------
help: ## Show all available targets
	@echo ""
	@echo "Clarios Energy - available targets:"
	@echo ""
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'
	@echo ""

# -----------------------------------------------------------------------------
# Environment
# -----------------------------------------------------------------------------
install: ## Install dependencies with uv and set up pre-commit hooks
	$(UV) python install 3.12
	$(UV) sync --all-groups
	$(PY) pre-commit install --install-hooks
	@echo "==> Environment ready. Next: cp .env.example .env && make up"

# -----------------------------------------------------------------------------
# Stack lifecycle
# -----------------------------------------------------------------------------
up: ## Start the full stack with docker compose
	$(DC) up -d --build --wait
	@$(DC) ps

down: ## Stop the stack
	$(DC) down --remove-orphans

logs: ## Tail logs from all services
	$(DC) logs -f --tail=100

restart: ## Restart the stack
	$(MAKE) down
	$(MAKE) up

# -----------------------------------------------------------------------------
# Quality gates
# -----------------------------------------------------------------------------
format: ## Auto-format code with ruff
	$(PY) ruff format .
	$(PY) ruff check --fix-only .

format-check: ## Verify formatting without modifying files
	$(PY) ruff format --check .

lint: ## Run ruff check
	$(PY) ruff check .

typecheck: ## Run mypy in strict mode
	$(PY) mypy

security: ## Run bandit and pip-audit
	$(PY) bandit -c pyproject.toml -r src scripts -q
	@mkdir -p reports
	# Audit the exported lockfile rather than the live environment: --no-emit-project
	# excludes this package itself, which is not on PyPI and would otherwise abort
	# the run under --strict.
	$(UV) export --format requirements-txt --no-emit-project --no-hashes --all-groups \
		-o reports/requirements.txt --quiet
	$(PY) pip-audit --strict --progress-spinner off -r reports/requirements.txt

test: ## Run the full test suite with coverage
	$(PY) pytest --cov --cov-report=term-missing --cov-report=xml --cov-report=html

test-unit: ## Run unit tests only (fast, no containers)
	$(PY) pytest -m "not integration and not e2e" --no-cov -q

test-integration: ## Run integration tests (requires database)
	$(PY) pytest -m integration --no-cov

check: format-check lint typecheck security frontend-check test ## Run the complete quality gate (this is what CI runs)
	@echo "==> All quality gates passed."

# -----------------------------------------------------------------------------
# Frontend (frontend/): the web app Caddy serves at /. Needs Node; the version
# CI and the image use is in frontend/.nvmrc.
# -----------------------------------------------------------------------------
frontend-install: ## Install the frontend's dependencies exactly as locked
	$(NPM) ci

frontend-check: ## Frontend gate: format, lint, type-check, test and build
	@test -d frontend/node_modules || { echo "error: the frontend's dependencies are not installed; run: make frontend-install" >&2; exit 1; }
	$(NPM) run check

frontend-format: ## Auto-format the frontend and apply safe lint fixes
	$(NPM) run format

frontend-dev: ## Serve the frontend on :5173 with live reload, against the running stack
	$(NPM) run dev

# -----------------------------------------------------------------------------
# Database
# -----------------------------------------------------------------------------
db-upgrade: ## Apply Alembic migrations to head
	$(ALEMBIC) upgrade head

db-downgrade: ## Roll back one migration
	$(ALEMBIC) downgrade -1

db-revision: ## Create a new autogenerated migration (msg="...")
	@test -n "$(msg)" || { echo "Usage: make db-revision msg=\"describe the change\""; exit 1; }
	$(ALEMBIC) revision --autogenerate -m "$(msg)"

db-reset: ## Drop, recreate, and re-migrate the database
	$(DC) exec -T db psql -U "$(POSTGRES_USER)" -d "$(POSTGRES_DB)" -v ON_ERROR_STOP=1 \
		-c 'DROP SCHEMA IF EXISTS gold, silver, bronze, reference CASCADE; DROP TABLE IF EXISTS public.alembic_version;'
	$(MAKE) db-upgrade

seed: ## Load reference data and synthetic sample data
	$(DC) run --rm --no-deps api python scripts/seed_reference_data.py
	$(DC) run --rm --no-deps api python scripts/generate_synthetic_data.py

# -----------------------------------------------------------------------------
# Equivalent batteries (EQUS). Each target is one or two CLI calls: the CLI owns
# every rule, and the connection comes from the settings the CLI reads.
# -----------------------------------------------------------------------------
equs-load: ## Land the EQUS workbooks of data/raw_excels in Bronze
	$(ENERGY_EXCELS) equs load-all --dir $(EXCELS_DIR)

equs-silver: ## Build EQUS Silver from Bronze and print the data-quality report
	$(ENERGY) equs build-silver

refresh: ## Bring gold.v_resumen_equ up to date, print column H [MONTH=YYYY-MM]
	$(ENERGY) equs refresh-gold $(if $(MONTH),--month $(MONTH))

refresh-all: ## Land data/raw_excels, build Silver, refresh Gold [MONTH=YYYY-MM]
	$(ENERGY_EXCELS) equs load-all --dir $(EXCELS_DIR)
	$(ENERGY) equs refresh-gold --with-silver $(if $(MONTH),--month $(MONTH))

resumen: ## Column H of a month: MONTH=YYYY-MM [FORMAT=json|csv] [SOURCE=closed]
	@test -n "$(MONTH)" || { echo "error: MONTH is required, for example: make resumen MONTH=2026-09" >&2; exit 1; }
	$(ENERGY) equs resumen-equ --month $(MONTH) $(if $(FORMAT),--format $(FORMAT)) $(if $(SOURCE),--source $(SOURCE))

close: ## Freeze a month's close: MONTH=YYYY-MM [ACCEPT_WARNINGS=1] [RECLOSE=1]
	@test -n "$(MONTH)" || { echo "error: MONTH is required, for example: make close MONTH=2026-09" >&2; exit 1; }
	$(ENERGY) equs close-month $(MONTH) $(if $(filter 1 yes true,$(ACCEPT_WARNINGS)),--accept-warnings) $(if $(filter 1 yes true,$(RECLOSE)),--reclose) $(if $(CLOSED_BY),--closed-by "$(CLOSED_BY)")

# In the container, the directory of OUTPUT is mounted so the file lands on the host.
report: ## EQ of a date range as JSON: START=YYYY-MM-DD END=YYYY-MM-DD [OUTPUT=file]
	@test -n "$(START)" -a -n "$(END)" || { echo "error: START and END are required, for example: make report START=2026-09-01 END=2026-09-30" >&2; exit 1; }
ifeq ($(RUNNER),host)
	$(EQUS_REPORT) --start $(START) --end $(END) $(if $(OUTPUT),--output "$(OUTPUT)")
else
	$(DC) run --rm --no-deps -T $(if $(OUTPUT),-v "$(abspath $(dir $(OUTPUT))):/app/out") api \
		equs-report --start $(START) --end $(END) $(if $(OUTPUT),--output "/app/out/$(notdir $(OUTPUT))")
endif

# -----------------------------------------------------------------------------
# Power BI: the read-only reporting login and the opt-in database port
# -----------------------------------------------------------------------------
powerbi: ## Create or renew the Power BI login and open the reporting port (127.0.0.1:5433)
	$(ENERGY) reporting create-reader
	$(DC) --profile reporting up -d --wait --no-deps reporting-bridge

powerbi-down: ## Close the reporting port opened by make powerbi
	$(DC) --profile reporting rm --stop --force reporting-bridge

# -----------------------------------------------------------------------------
# Chat assistant (docs/chatbot-plan.md)
# -----------------------------------------------------------------------------
chat-ui: ## The assistant's development page on the host, at http://localhost:8501 (needs CHAT_API_KEY)
	$(UV) run --extra chat-ui streamlit run scripts/chat_streamlit.py \
		--server.headless true --server.address 127.0.0.1 --browser.gatherUsageStats false

# -----------------------------------------------------------------------------
# Energy baseline models (ADR 0012). Training reads the energy workbooks of
# data/ (ENERGY_DATA_DIR) and needs scikit-learn and statsmodels (the analytics
# extra); the api image has neither, so it runs on the host. The database
# publishes no port, so a short-lived relay (alpine/socat) opens
# 127.0.0.1:$(MODELS_RELAY_PORT) to it for the run and is removed afterwards,
# whatever happens. The API reads the models from gold.baseline_models.
# -----------------------------------------------------------------------------
MODELS_RELAY := clarios-models-relay
MODELS_RELAY_PORT ?= 5434
MODELS_NETWORK ?= $(or $(COMPOSE_PROJECT_NAME),clarios-energy)_backend
MODELS_ENERGY = DATABASE_URL= POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=$(MODELS_RELAY_PORT) $(PY) energy

models-train: ## Train the energy baseline models on the host and store them in Gold [MODEL=key] [DRY_RUN=1]
	@docker run --rm -d --name $(MODELS_RELAY) --network $(MODELS_NETWORK) \
		-p 127.0.0.1:$(MODELS_RELAY_PORT):5432 alpine/socat \
		TCP-LISTEN:5432,fork,reuseaddr TCP:db:5432 >/dev/null
	@trap 'docker stop $(MODELS_RELAY) >/dev/null' EXIT; \
		$(MODELS_ENERGY) models train $(if $(MODEL),--model $(MODEL)) $(if $(filter 1 yes true,$(DRY_RUN)),--dry-run)

models-show: ## List the energy baseline models in force
	@docker run --rm -d --name $(MODELS_RELAY) --network $(MODELS_NETWORK) \
		-p 127.0.0.1:$(MODELS_RELAY_PORT):5432 alpine/socat \
		TCP-LISTEN:5432,fork,reuseaddr TCP:db:5432 >/dev/null
	@trap 'docker stop $(MODELS_RELAY) >/dev/null' EXIT; $(MODELS_ENERGY) models show

# The Bayesian counterparts (ADR 0013): the same rows through the same relay,
# drawn with NUTS (nutpie by default; SAMPLER=pymc for PyMC's own, one process).
# Needs the bayes and analytics extras. The posteriors go to BAYES_MODELS_DIR
# (models/bayes), which git ignores; a model that did not converge is not stored.
MODELS_BAYES_ENERGY = DATABASE_URL= POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=$(MODELS_RELAY_PORT) \
	$(UV) run --extra bayes --extra analytics energy

models-bayes-train: ## Train the Bayesian baseline models on the host [MODEL=key] [PRIORS=diffuse|tight] [SAMPLER=nutpie|pymc] [DRY_RUN=1] [NO_SENSITIVITY=1]
	@docker run --rm -d --name $(MODELS_RELAY) --network $(MODELS_NETWORK) \
		-p 127.0.0.1:$(MODELS_RELAY_PORT):5432 alpine/socat \
		TCP-LISTEN:5432,fork,reuseaddr TCP:db:5432 >/dev/null
	@trap 'docker stop $(MODELS_RELAY) >/dev/null' EXIT; \
		$(MODELS_BAYES_ENERGY) models bayes train $(if $(MODEL),--model $(MODEL)) \
		$(if $(PRIORS),--priors $(PRIORS)) $(if $(SAMPLER),--sampler $(SAMPLER)) \
		$(if $(filter 1 yes true,$(NO_SENSITIVITY)),--no-sensitivity) \
		$(if $(filter 1 yes true,$(DRY_RUN)),--dry-run)

models-bayes-show: ## List the Bayesian baseline models in force (reads BAYES_MODELS_DIR only)
	@$(UV) run energy models bayes show

# -----------------------------------------------------------------------------
# Housekeeping
# -----------------------------------------------------------------------------
clean: ## Remove caches, build artifacts, and coverage reports
	rm -rf reports .coverage .coverage.* coverage.xml htmlcov dist build .eggs frontend/dist
	rm -rf .pytest_cache .ruff_cache .mypy_cache .hypothesis
	find . -type d -name '__pycache__' -not -path './.venv/*' -prune -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name '*.py[co]' -not -path './.venv/*' -delete 2>/dev/null || true
	@echo "==> Workspace cleaned."
