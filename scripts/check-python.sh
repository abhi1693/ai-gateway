#!/usr/bin/env bash
# Run the same locked Python checks locally and in CI.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -e backend/runtime ]]; then
  echo "backend/runtime must not exist" >&2
  exit 1
fi
for module in backend/*.py; do
  case "${module##*/}" in
    catalog.py|export_openapi.py|gateway.py|manage.py|metadata_worker.py|migrate.py) ;;
    *) echo "Unexpected backend root module: $module" >&2; exit 1 ;;
  esac
done

paths=(backend/*.py backend/api backend/caching backend/catalog_sync backend/completion_pipeline backend/concurrency backend/config backend/costs backend/identity backend/inference backend/jobs backend/media backend/model_registry backend/models backend/observability backend/price_feeds backend/protocols backend/providers backend/storage backend/tests scripts .github/scripts .github/tests)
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
