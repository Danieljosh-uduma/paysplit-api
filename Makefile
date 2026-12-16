# PaySplit API - common commands. Run from the api/ folder.
# Every Python command goes through uv.

# API_PORT, not PORT: a shell that already sets PORT would override the default.
API_PORT ?= 8000
API_HOST ?= 127.0.0.1

.DEFAULT_GOAL := help
.PHONY: help install env dev start test check seed-demo credit clean

help: ## Show this list
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

install: ## Install dependencies from uv.lock
	uv sync

env: ## Create .env from .env.example (skips if .env exists)
	@test -f .env && echo ".env already exists" || (cp .env.example .env && echo "Created .env - fill in the keys")

dev: ## Run the API with auto-reload
	uv run uvicorn app.main:app --reload --host $(API_HOST) --port $(API_PORT)

start: ## Run the API without reload
	uv run uvicorn app.main:app --host $(API_HOST) --port $(API_PORT)

test: ## Run the tests
	uv run pytest -q

check: ## Check that the app imports and compiles
	uv run python -m compileall -q app

seed-demo: ## Create the demo user and insufficient-funds split in local SQLite
	uv run python -m app.seed_demo --apply

AMOUNT ?= 50000
credit: ## Credit an existing account in naira (EMAIL=you@example.com AMOUNT=50000)
	@test -n "$(EMAIL)" || (echo "Use: make credit EMAIL=you@example.com AMOUNT=50000" && exit 1)
	uv run python -m app.credit_account --apply --email "$(EMAIL)" --amount "$(AMOUNT)"

clean: ## Remove Python caches
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache
