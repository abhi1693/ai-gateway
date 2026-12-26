#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
node --test --experimental-test-coverage --test-coverage-include='frontend/src/**' \
  --test-coverage-include='frontend/next.config.ts' \
  --test-coverage-exclude='frontend/src/lib/api/generated.ts' \
  --test-reporter=spec --test-reporter-destination=stdout \
  --test-reporter=lcov --test-reporter-destination=frontend/frontend.info \
  frontend/tests/*.test.mjs
