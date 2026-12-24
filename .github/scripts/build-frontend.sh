#!/usr/bin/env bash
set -euo pipefail
# Run from frontend/. Next generates route types during the build.
BROWSER_COVERAGE=1 npm run build
npm run typecheck
tar -czf workspace.tar.gz out
mkdir -p diagnostics
BROWSER_COVERAGE="$PWD/diagnostics/coverage" npm run test:workspace -- diagnostics 2>&1 | tee diagnostics/workspace.log
cp diagnostics/coverage/workspace/lcov.info workspace.info
