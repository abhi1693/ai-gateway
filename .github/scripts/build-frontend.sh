#!/usr/bin/env bash
set -euo pipefail
# Run from frontend/. Next generates route types during the build.
BROWSER_COVERAGE=1 npm run build
npm run typecheck
tar -czf workspace.tar.gz out
mkdir -p diagnostics
bash ../scripts/test-postgres.sh --browser -k lighthouse -q
npm run test:lighthouse-url
