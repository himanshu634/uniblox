.DEFAULT_GOAL := help
.PHONY: help setup install env db-up db-down db-reset db-logs db-shell migrate seed migration downgrade dev run test test-one load lint format

help: ## List the available commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

setup: install env db-up migrate seed ## First-time setup: install deps, create .env, start, migrate and seed the database

install: ## Install dependencies into .venv with uv
	uv sync

env: ## Create .env from .env.example (keeps an existing .env)
	@test -f .env || (cp .env.example .env && echo "Created .env")

db-up: ## Build and start Postgres in Docker, wait until it is ready
	docker compose up -d --build --wait db

db-down: ## Stop Postgres (data is kept)
	docker compose down

db-reset: ## Delete the database volume, start a fresh Postgres, migrate and seed it
	docker compose down -v
	docker compose up -d --build --wait db
	uv run alembic upgrade head
	uv run python -m app.seed

db-logs: ## Follow the Postgres logs
	docker compose logs -f db

db-shell: ## Open psql in the database container
	docker compose exec db psql -U uniblox -d uniblox

migrate: ## Apply all migrations to the dev database
	uv run alembic upgrade head

seed: ## Add the sample products if the products table is empty
	uv run python -m app.seed

migration: ## Generate a migration from model changes: make migration M="add x to y"
	@test -n "$(M)" || (echo 'Usage: make migration M="what changed"' && exit 1)
	uv run alembic revision --autogenerate -m "$(M)"

downgrade: ## Undo the last migration on the dev database
	uv run alembic downgrade -1

dev: ## Run the API with auto-reload on http://localhost:8000
	uv run fastapi dev

run: ## Run the API without reload
	uv run fastapi run

test: ## Run the full test suite
	uv run pytest

test-one: ## Run one test: make test-one T=tests/test_health.py::test_health
	uv run pytest $(T) -q

load: ## Load test a running server (make run first): make load ARGS="--carts 500"
	uv run python scripts/load_test.py $(ARGS)

lint: ## Check lint and formatting
	uv run ruff check .
	uv run ruff format --check .

format: ## Fix lint issues and format the code
	uv run ruff check --fix .
	uv run ruff format .
