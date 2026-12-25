#!/usr/bin/env bash
set -euo pipefail
shellcheck backend/entrypoint.sh scripts/*.sh scripts/ci/*.sh .github/scripts/*.sh
bash scripts/check-monitoring.sh
docker compose -f compose.yaml --env-file .env.example config --format json |
  jq -e '
    .services as $s |
    ($s.migrate.depends_on.postgres.condition == "service_healthy") and
    ([$s.router, $s.worker, $s.migrate] |
      all(.image == $s.router.image and .build.context != null and
          .develop.watch == null and
          .read_only == true and
          (.cap_drop | index("ALL")) != null and
          (.security_opt | index("no-new-privileges:true")) != null)) and
    ([$s.router, $s.worker] |
      all(.depends_on.migrate.condition == "service_completed_successfully"))
  '
docker compose -f compose.yaml -f compose.override.yaml -f compose.watch.yaml \
  --env-file .env.example config --format json |
  jq -e '
    .services as $s |
    ($s.migrate.image != $s.router.image) and
    ($s.migrate.develop.watch == null) and
    ($s.router.develop.watch == $s.worker.develop.watch) and
    ($s.router.develop.watch | any(.[];
      (.path | endswith("/backend")) and
      (.ignore | index("tests/") != null) and
      (.ignore | index("migrations/") != null))) and
    ($s.router.develop.watch | any(.[];
      (.path | endswith("/frontend")) and
      (.ignore | index("tests/") != null))) and
    ([$s.router, $s.worker] | all(
      .depends_on.postgres.condition == "service_healthy" and
      .depends_on.migrate == null))
  '
kubectl kustomize deploy > /dev/null
python3 -m unittest discover -s backend/tests -p test_release_ci.py
