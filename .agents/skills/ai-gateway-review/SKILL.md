---
name: ai-gateway-review
description: Review AI Gateway changes and PR readiness for correctness, security, regressions, and test evidence.
---

# Review an AI Gateway change

Use this skill for a review request or before submitting a substantial change. Compare the diff with the request,
current call sites, tests, and the applicable contracts. Report findings by severity with a concrete file and line;
separate confirmed defects from risks and missing evidence. If the task is review-only, do not edit the change.
Use the installed Superpowers code-review skills for a substantial change when an independent review would add
useful evidence. Keep findings tied to current code and a reproducible consequence.

Pay particular attention where the diff touches:

- Account or workspace boundaries, authentication, CSRF, grants, and record ownership.
- Provider credentials, OAuth, URLs, logs, request and response bodies, and secret-bearing artifacts.
- Streaming or retry behavior, cancellation, background jobs, and usage or cost settlement.
- Alias policy, budget enforcement, unknown prices, and provider pricing units or context tiers.
- Alembic migrations, generated OpenAPI and Orval files, deployed configuration, and rollback claims.
- Keyboard access, focus, labels, loading and error states for interface changes.

For changes to authorization, custom provider endpoints, or outbound requests, trace a concrete attack path through
the affected code. Check object-level workspace access, field exposure, SSRF defenses, redirect targets, and secret
handling where relevant. Use the [OWASP API Security Review](https://github.com/OWASP/secure-agent-playbook)
for a requested API audit; do not treat its broad checklist as a demand to change unrelated endpoints. For Python
structure, use [Python Design Patterns](https://github.com/wshobson/agents)
to question coupling and proposed layers, not to require more layers.

For LLM-facing changes, map untrusted prompts, retrieved web content, files, provider outputs, and tool calls across
the gateway's trust boundaries. Review prompt injection, cross-workspace data exposure, unsafe output handling,
unbounded consumption, and tool permissions where the gateway controls them. Use
[OWASP llm-risk-assess](https://github.com/OWASP/secure-agent-playbook) for a requested full AI risk assessment;
test with local fixtures and do not send private prompts or credentials to an external probe.

For interface changes, use `ai-gateway-design` to check the current rendered task, responsive states, and any
claimed accessibility or performance evidence. A screenshot of one viewport does not establish that
the full journey works.

For PR readiness, use `.github/PULL_REQUEST_TEMPLATE.md` without changing its structure. Validate a body file with
`python3 .github/scripts/check-pr-template.py --body-file <path>` and read back the submitted PR. For issues, use
the matching form and `.github/scripts/check-issue-template.py`. When a PR exists, check its current branch protection
and CI checks for the head; old run results do not validate a new commit. Read all PR comments, reviews, inline
threads, and automated findings. Fix or explain each actionable concern, reply after the fix is committed with
verification evidence, and resolve addressed threads. Recheck feedback after pushing. A green build does not prove
a live deployment.
