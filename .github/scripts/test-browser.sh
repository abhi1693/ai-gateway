#!/usr/bin/env bash
set -euo pipefail
tar -xzf workspace.tar.gz -C frontend
[[ -s frontend/out/index.html ]]
export BROWSER_COVERAGE="$PWD/reports/coverage"
export BROWSER_ARTIFACTS="$PWD/reports/browser"
mkdir -p "$BROWSER_ARTIFACTS"
uv run --project backend --locked --no-build pytest backend/tests/*_browser.py \
  --junitxml=reports/browser.xml 2>&1 | tee "$BROWSER_ARTIFACTS/pytest.log"
cat "$BROWSER_COVERAGE"/*/lcov.info > reports/browser.info
