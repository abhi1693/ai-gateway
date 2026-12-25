---
name: github-workflow-quality
description: Change or diagnose AI Gateway GitHub Actions using the shared abhi1693/actions contracts and evidence.
---

# Maintain GitHub workflow quality

Use for `.github/workflows/`, release gates, action pins, secrets, permissions, or a CI failure that points to a
workflow. First inspect the caller and the pinned revision of `abhi1693/actions`. Read the actual `workflow_call`
inputs, outputs, secrets, permissions, and validation fixtures at that revision before changing a caller. Use the
existing Python, Node, Compose, security, or container workflow when it fits; add a local job only for work the shared
contract cannot express. Keep caller and shared-workflow changes scoped to their owning repositories.

For failures, inspect the exact run, head SHA, failed job, and logs. Reproduce the relevant command locally when
possible. Preserve immutable full-SHA action and reusable-workflow pins, least-privilege token permissions, safe
event triggers, and secret boundaries. Do not bypass a failed scan, disable a gate, or publish an unverified image
digest to make CI green. Review shell quoting, cleanup, and exit-code handling in changed scripts.

For a workflow edit, run `actionlint` and `zizmor` as executable checks. Use the shared repository's pinned
`actionlint` invocation or pinned one-off tools when local binaries are absent; report an attempted but unavailable
check and its obstacle.
Run the repository's focused contract or script tests. A change in `abhi1693/actions` also needs its existing
`tests/test_contracts.py`, runtime fixtures, and `.github/workflows/validate.yml` checks. A local parse or contract
pass does not prove a hosted workflow ran. For coverage or test-report changes, inspect the hosted SonarQube import
logs and PR quality gate conditions; artifact creation alone does not prove the reports were mapped to source files.
Before pushing such changes, inspect the current SonarQube analysis and local reports for scope or mapping gaps.
For CI speed changes, compare duration and correctness on equivalent jobs before and after; do not trade scan or
test coverage for speed. Report the observed run state without polling when the user asks to stop.

Use [github-actions-security](https://github.com/konstruktoid/agent-instructions-skills)
for a deeper workflow security review and
[bash-defensive-patterns](https://github.com/wshobson/agents)
for nontrivial shell changes. Apply their relevant checks to this repository's contracts, not their example YAML.
Consult the deployment-pipeline-design or github-actions-templates skills from
[wshobson/agents](https://github.com/wshobson/agents) only for a release redesign or an unfamiliar workflow shape.
