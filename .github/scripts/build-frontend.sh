#!/usr/bin/env bash
set -euo pipefail
# Run from frontend/. Next generates route types during the build.
npm run build
npm run typecheck
tar -czf workspace.tar.gz out
mkdir -p diagnostics
npm run test:workspace -- diagnostics 2>&1 | tee diagnostics/workspace.log
