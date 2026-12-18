#!/bin/sh
set -eu
umask 077
case "${1:-}" in
  migrate)
    exec /opt/codex/.venv/bin/python /opt/codex/migrate.py ;;
  router|device-login)
    exec /opt/codex/.venv/bin/python /opt/codex/gateway.py "$@" ;;
  *) exec codex "$@" ;;
esac
