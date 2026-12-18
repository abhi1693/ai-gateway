#!/bin/sh
set -eu
umask 077
case "${1:-}" in
  router|app-server|device-login)
    exec /opt/codex/.venv/bin/python /opt/codex/gateway.py "$@" ;;
  *) exec codex "$@" ;;
esac
