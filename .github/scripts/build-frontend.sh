#!/usr/bin/env bash
set -euo pipefail
# Run from frontend/. Next generates route types during the build.
snapshots=$(mktemp -d)
trap 'rm -rf "$snapshots"' EXIT
NODE_V8_COVERAGE="$snapshots" BROWSER_COVERAGE=1 npm run build
node tests/render-coverage.cjs "$snapshots" diagnostics/render
node tests/check-export.cjs diagnostics/render/lcov.info
cat diagnostics/render/lcov.info >> frontend.info
npm run typecheck
tar -czf workspace.tar.gz out
mkdir -p diagnostics
bash ../scripts/test-postgres.sh --browser -k lighthouse -q
npm run test:lighthouse-url
