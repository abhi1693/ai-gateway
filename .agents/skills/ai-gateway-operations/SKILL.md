---
name: ai-gateway-operations
description: Review AI Gateway metrics, traces, operational alerts, and reliability targets against actual evidence.
---

# Maintain useful observability and reliability

Use for metrics, logs, traces, dashboards, alert rules, or SLO proposals. Inspect `backend/observability/`,
`deploy/monitoring/RUNBOOK.md`, and `deploy/monitoring/` before adding instrumentation. Reuse the existing request and
trace IDs, metric names, and sanitization rules. Keep prompts, responses, credentials, token secrets, and raw
provider errors out of logs, metrics, traces, and review artifacts. Metric label values must stay bounded; never
label a series with a user, workspace, token, prompt, request, or trace ID.

Choose signals that answer a concrete operational question: request availability, latency, errors, worker progress,
queue saturation, database pool wait, and telemetry loss. Distinguish gateway behavior from upstream model delay
and provider failure. Validate new rules and dashboard expressions with `bash scripts/check-monitoring.sh`, which
checks Prometheus config, alert fixtures, and Grafana queries. Test any new label or rule against representative
samples and check that it has a useful runbook and owner.

For an SLO, define the user-visible event and denominator, exclusions, data source, and measurement window. Measure
the current SLI before proposing a target. Keep measured values, proposed targets, and approved targets distinct;
do not copy example percentages or create paging from an unapproved objective. Existing operational Prometheus
alerts are separate from user-facing budget alerts, which remain out until notification delivery exists.

Use [python-observability](https://github.com/wshobson/agents) and
[slo-implementation](https://github.com/wshobson/agents) for deeper reviews of a relevant change. Their sample
instrumentation and thresholds do not replace the application's current telemetry contracts.
