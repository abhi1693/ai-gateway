#!/usr/bin/env bash
# Validate examples without a collector, a running database or live credentials.
set -euo pipefail
cd "$(dirname "$0")/../deploy/monitoring"
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
cp alerts.yml "$temp"
sed 's|/run/secrets/ai-gateway-metrics|/dev/null|' prometheus.yml > "$temp/prometheus.yml"
promtool check config "$temp/prometheus.yml"
promtool test rules alerts.test.yml
# Make promtool parse every PromQL expression in the dashboard.
jq -e '(.panels|length)>0 and all(.panels[]; .targets|length>0)' grafana.json >/dev/null
jq '{groups:[{name:"panels",rules: [.panels[].targets[].expr] | to_entries | map({record:("panel_"+(.key|tostring)),expr:.value})}]}' grafana.json > "$temp/panels.yml"
promtool check rules "$temp/panels.yml"
