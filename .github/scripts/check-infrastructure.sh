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
          .develop.watch == $s.router.develop.watch and
          (.develop.watch | any(.[]; .action == "rebuild" and
            (.path | endswith("/backend")) and
            (.ignore | index("tests/") != null) and
            (.ignore | index("migrations/") == null))) and
          (.develop.watch | any(.[]; .action == "rebuild" and
            (.path | endswith("/frontend")) and
            (.ignore | index("tests/") != null))) and
          (.develop.watch | any(.[]; .action == "rebuild" and
            (.path | endswith("/Dockerfile")))) and
          .read_only == true and
          (.cap_drop | index("ALL")) != null and
          (.security_opt | index("no-new-privileges:true")) != null)) and
    ([$s.router, $s.worker] |
      all(.depends_on.migrate.condition == "service_completed_successfully"))
  '
kubectl kustomize deploy > /dev/null
python3 -m unittest discover -s backend/tests -p test_release_ci.py
