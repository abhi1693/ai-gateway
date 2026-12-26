#!/usr/bin/env bash
set -euo pipefail
tar -xzf workspace.tar.gz -C frontend
[[ -s frontend/out/index.html ]]
export BROWSER_COVERAGE="$PWD/reports/coverage"
export BROWSER_ARTIFACTS="$PWD/reports/browser"
mkdir -p "$BROWSER_ARTIFACTS"
shard=${1:-}
count=${2:-}
pytest_args=(backend/tests/*_browser.py)
report=reports/browser.xml
coverage_report=reports/browser.info
if [[ -n $shard ]]; then
  [[ $shard =~ ^[1-9][0-9]*$ && $count =~ ^[1-9][0-9]*$ ]] || exit 2
  pytest_args+=("--test-shard=$shard/$count")
  report="reports/browser-shard-$shard.xml"
  coverage_report="reports/browser-shard-$shard.info"
fi
export COVERAGE_FILE="$PWD/reports/coverage-browser-${shard:-all}"
uv run --project backend --locked --no-build coverage run \
  --source=backend,scripts --omit='*/backend/tests/*,*/backend/migrations/*,*/backend/.venv/*' \
  -m pytest "${pytest_args[@]}" \
  "--junitxml=$report" --junitprefix=backend 2>&1 | tee "$BROWSER_ARTIFACTS/pytest.log"
cat "$BROWSER_COVERAGE"/*/lcov.info > "$coverage_report"
