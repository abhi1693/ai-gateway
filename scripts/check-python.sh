#!/usr/bin/env bash
# Run the same locked Python checks locally and in CI.
set -euo pipefail
cd "$(dirname "$0")/.."

paths=(backend/runtime backend/tests scripts .github/scripts .github/tests)
run=(uv run --project backend --locked --no-build)
config=backend/pyproject.toml

case "$*" in
  "") ;;
  --fix)
    "${run[@]}" ruff check --fix-only "${paths[@]}"
    "${run[@]}" isort --settings-path "$config" "${paths[@]}"
    "${run[@]}" black --config "$config" --workers 4 "${paths[@]}"
    ;;
  *)
    echo "Usage: $0 [--fix]" >&2
    exit 2
    ;;
esac

"${run[@]}" isort --settings-path "$config" --check-only --diff "${paths[@]}"
"${run[@]}" black --config "$config" --workers 4 --check --diff "${paths[@]}"
"${run[@]}" flake8 --config .flake8 --jobs 4 "${paths[@]}"
"${run[@]}" ruff check "${paths[@]}"
