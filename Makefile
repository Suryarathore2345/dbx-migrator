# Makefile — Databricks Migration Framework
# ==========================================
# Usage: make <target>

.PHONY: help install test test-unit test-integration lint format type-check clean \
        dry-run migrate discover docs

PYTHON   = poetry run python
PYTEST   = poetry run pytest
TYPER    = poetry run dbx-migrate
CONFIG   ?= configs/aws_to_azure_prod.yaml

help:
	@echo "Databricks Migration Framework"
	@echo ""
	@echo "Development:"
	@echo "  make install        Install all dependencies"
	@echo "  make test           Run all tests"
	@echo "  make test-unit      Run unit tests only"
	@echo "  make test-int       Run integration tests only"
	@echo "  make lint           Run ruff linter"
	@echo "  make format         Run black formatter"
	@echo "  make type-check     Run mypy"
	@echo ""
	@echo "Migration:"
	@echo "  make discover       Discover resources on source"
	@echo "  make dry-run        Run migration in dry-run mode"
	@echo "  make migrate        Run live migration (requires .env)"
	@echo ""
	@echo "  CONFIG=configs/aws_to_azure_prod.yaml (override with CONFIG=...)"

install:
	poetry install --with dev

test:
	$(PYTEST) tests/ -v --cov=src --cov-report=term-missing

test-unit:
	$(PYTEST) tests/unit -v

test-int:
	$(PYTEST) tests/integration -v

lint:
	poetry run ruff check src/ tests/

format:
	poetry run black src/ tests/ plugins/

type-check:
	poetry run mypy src/ --ignore-missing-imports

clean:
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -name "*.pyc" -delete
	rm -rf .coverage coverage.xml htmlcov/ .mypy_cache/ .ruff_cache/

discover:
	$(TYPER) discover --config $(CONFIG)

dry-run:
	$(TYPER) run --config $(CONFIG) --dry-run

migrate:
	$(TYPER) run --config $(CONFIG)

init-config:
	$(TYPER) init --output configs/my_migration.yaml
