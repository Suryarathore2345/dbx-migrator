#!/usr/bin/env bash
# scripts/bootstrap.sh
# ─────────────────────
# One-shot developer environment setup.
# Run once after cloning the repo.

set -euo pipefail

echo "╔══════════════════════════════════════╗"
echo "  Databricks Migration Framework Setup"
echo "╚══════════════════════════════════════╝"

# ── Check Python ────────────────────────────────────────────────────────────
PYTHON_VERSION=$(python3 --version 2>&1 | awk '{print $2}')
REQUIRED="3.10"
if [[ "$(printf '%s\n' "$REQUIRED" "$PYTHON_VERSION" | sort -V | head -n1)" != "$REQUIRED" ]]; then
    echo "ERROR: Python $REQUIRED+ required (found $PYTHON_VERSION)"
    exit 1
fi
echo "✓ Python $PYTHON_VERSION"

# ── Poetry ───────────────────────────────────────────────────────────────────
if ! command -v poetry &>/dev/null; then
    echo "Installing Poetry …"
    curl -sSL https://install.python-poetry.org | python3 -
    export PATH="$HOME/.local/bin:$PATH"
fi
echo "✓ Poetry $(poetry --version)"

# ── Install dependencies ────────────────────────────────────────────────────
poetry install --with dev
echo "✓ Dependencies installed"

# ── Create .env ──────────────────────────────────────────────────────────────
if [ ! -f .env ]; then
    cp .env.example .env
    echo "✓ .env created from .env.example — fill in your credentials"
else
    echo "  .env already exists – skipping"
fi

# ── Create log dirs ──────────────────────────────────────────────────────────
mkdir -p logs/runs logs/reports logs/checkpoints
echo "✓ Log directories created"

# ── Run tests ────────────────────────────────────────────────────────────────
echo ""
echo "Running unit tests …"
poetry run pytest tests/unit -q --tb=short
echo "✓ Unit tests passed"

echo ""
echo "Setup complete. Usage:"
echo "  poetry run dbx-migrate run --config configs/aws_to_azure_prod.yaml --dry-run"
echo "  poetry run dbx-migrate discover --config configs/aws_to_azure_prod.yaml"
echo "  poetry run pytest tests/ -v"
