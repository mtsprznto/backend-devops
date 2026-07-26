# =============================================================================
# Makefile -- Common operations for the blog API
# =============================================================================
# Usage: make <target>
# Run `make help` to see all available targets.

.PHONY: help setup dev test seed lint format clean

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-15s\033[0m %s\n", $$1, $$2}'

setup: ## Build containers, run migrations, seed database
	docker compose build
	docker compose up -d db redis
	@echo "Waiting for database..."
	@sleep 3
	docker compose run --rm app python manage.py migrate --noinput
	@echo "Setup complete. Run 'make dev' to start."

dev: ## Start development environment (with hot-reload)
	docker compose up

dev-d: ## Start development environment (detached)
	docker compose up -d

test: ## Run test suite
	docker compose run --rm app python -m pytest -v

seed: ## Populate database with test data (100k posts, 500k comments)
	docker compose run --rm app python manage.py seed

lint: ## Run ruff linter
	ruff check .

format: ## Run ruff formatter
	ruff format .

migrate: ## Run database migrations
	docker compose run --rm app python manage.py migrate --noinput

shell: ## Open Django shell
	docker compose run --rm app python manage.py shell

logs: ## View container logs
	docker compose logs -f

stop: ## Stop all containers
	docker compose down

clean: ## Stop containers and remove volumes (deletes all data)
	docker compose down -v
