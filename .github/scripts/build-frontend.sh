#!/usr/bin/env bash
set -euo pipefail
# Run from frontend/. Next generates route types during the build.
node tests/render-coverage.cjs
node tests/check-export.cjs
cat diagnostics/render/lcov.info >> frontend.info
npm run typecheck
tar -czf workspace.tar.gz out
mkdir -p diagnostics
bash ../scripts/test-postgres.sh --browser -k lighthouse -q
npm run test:lighthouse-url
