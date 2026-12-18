#!/bin/sh
# BusyBox-native check; do not start another Node runtime to read one marker.
set -eu
marker=${1:-/var/lib/codex-runtime/.retention-health}
[ -r "$marker" ] || exit 1
stamp=''
IFS= read -r stamp < "$marker" || [ -n "$stamp" ] || exit 1
case "$stamp" in
  ''|*[!0-9]*|0*) exit 1 ;;
esac
# Date.now() writes exactly thirteen decimal digits for the supported epoch.
[ "${#stamp}" -eq 13 ] || exit 1
now=$(date +%s)
stamp_seconds=$((stamp / 1000))
[ "$stamp_seconds" -le "$now" ] && [ "$((now - stamp_seconds))" -lt 90 ]
