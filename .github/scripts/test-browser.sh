#!/usr/bin/env bash
set -euo pipefail
tar -xzf workspace.tar.gz -C frontend
test -s frontend/out/index.html
export BROWSER_ARTIFACTS="$PWD/reports/browser"
mkdir -p "$BROWSER_ARTIFACTS"
uv run --project backend --locked pytest backend/tests/*_browser.py \
  --junitxml=reports/browser.xml 2>&1 | tee "$BROWSER_ARTIFACTS/pytest.log"
