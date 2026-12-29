---
name: ai-gateway-design
description: Audit, propose, implement, or review AI Gateway interface changes against rendered tasks and shared UI.
---

# Design an AI Gateway interface change

Use this skill for public and signed-in pages, shared controls, responsive behavior, accessibility, and
user-facing copy. Start with the current checkout and rendered UI. Read `frontend/src/ui/README.md` and
`ACCESSIBILITY.md` when they apply. Local `artifacts/engineering/ux/` baselines explain past decisions but may describe
old routes or account models.

## Match the work to the deliverable

| Work | Required evidence |
| --- | --- |
| Audit | Target and journey, baseline screen and states, findings with causes, and ranked remedies. |
| Proposal | Audit, two directions and trade-offs, phone and desktop order, states, acceptance criteria. |
| Implementation | Baseline, scoped design decision, code and focused tests, rendered before and after review. |
| Verification | Current rendered target, affected journeys and states, check results and unresolved defects. |

For a small copy or control fix, record the relevant state and test it directly. For a new page, shared component,
navigation change, or substantial redesign, inspect representative consumers and the whole journey. Reuse a prior
capture only when checkout, data, viewport, and UI state match. An audit or proposal does not authorize code changes.

## Establish the target and task

1. Check the branch, commit, and working tree. Identify the route, account or workspace, signed-in state, viewport,
   data source, and affected action. Confirm a running server serves this checkout before trusting its screenshots.
2. State who needs the page, what they are trying to finish, and how they arrive, continue, and return. Inspect
   destinations and related screens before changing navigation or promises. Trace the API contract for displayed
   status, eligibility, model access, usage, and costs.
3. Inspect the current screen at desktop and phone widths, including its first viewport and full page. Record
   initial, loading, empty, populated, error, and permission states that affect the task. Use synthetic data or
   intercepted requests for sensitive or hard-to-reproduce states. Label mock data visibly in review artifacts.
4. Compare at least two directions for a substantial change against task completion, scope clarity, responsive
   behavior, accessibility, performance, and implementation cost. Record the rejected direction and why. For a
   small fix, explain the chosen adjustment without creating artificial alternatives.

## Research with a purpose

Start from the current screen and AI Gateway's existing controls. For a new page or substantial redesign, inspect
relevant design patterns and at least one concrete reference beyond this app when it helps resolve a specific
problem. Use Hallmark for an identity and hierarchy audit, Astryx for layout or interaction patterns, 21st for
rendered component references, and Unslop for a structured critique when those tools are available and useful.
Record what each reference contributes and where it conflicts with the task. Review rendered examples instead of
relying on search snippets. Do not paste a template into the app or send private workspace data to an external tool.
An unavailable optional tool is not a blocker; complete the equivalent source and browser review. For an
accessibility review, use [web-design-guidelines](https://github.com/vercel-labs/agent-skills) as an additional
code review lens when available; verify the rendered task yourself.

## Apply AI Gateway's product rules

- Make the active account or workspace and the effect of switching context clear. Keep budgets directly visible in
  navigation. Never place a token, provider key, prompt, or response body in a URL, screenshot, or review artifact.
- Distinguish provider, connection, model, workspace alias, and API token. Show route-specific policy where direct
  and alias paths differ. A public catalog entry does not establish access for the current token.
- Distinguish provider quota from gateway usage and budget. Show time window, reset, freshness, and scope when
  available. Missing or stale measurements are unknown, not zero or full capacity. Do not invent prices, coverage,
  provider health, notifications, or available models to fill an empty screen.
- Preserve useful content when one request fails. After a successful mutation, update the affected view without
  discarding active filters, pagination, or input unnecessarily. Check refresh and direct entry to detail routes.
- Keep implementation history, release notes, internal architecture, and unexplained technical labels out of task
  flows. Use concise copy that names the action and its consequence.

## Design with the existing system

Read `frontend/src/ui/README.md`, `frontend/src/ui/tokens.css`, and `ACCESSIBILITY.md` before introducing a control.
For routing or rendering changes, check the docs shipped with the installed Next.js version before changing code.
Use the gallery to inspect shared UI. Atoms own controls; molecules combine controls and labels; organisms handle
tables, dialogs, and larger interactions; templates arrange pages and navigation. Feature folders own business
decisions and API calls. New or changed lower atomic layers must not import higher layers or feature components;
shared UI may use domain-neutral helpers from `lib/`. A repeated pattern belongs in shared UI only when its
semantics and behavior are genuinely shared. Keep one-off composition local.

Specify content limits, variants, visible labels, errors, pending behavior, and fallback before styling. Sketch the
phone and desktop reading order for a substantial change. Keep visual, DOM, and keyboard order coherent. Put the
primary action near the task, avoid competing primary buttons, and do not let decorative panels bury useful data.
Use the established tokens, typography, spacing, focus treatment, and table behavior; review long names, missing
logos, narrow containers, and absent values. Avoid fabricated activity, generic slogans, gratuitous decoration,
and screenshots that imply synthetic metrics are live.

## Verify the whole interaction

Check navigation, submit, validation, success, cancellation, failure, retry, back, and refresh where applicable.
Test keyboard and pointer use, focus movement and return, accessible names, headings, status messages, and dialog
dismissal. Check zoom, text wrapping, reduced motion, and narrow screens. For a shared control, review a short and a
busy consumer, including the narrowest container. Check slow/partial data, one/many/long records, stale results,
and permission errors when those states can change the decision a user makes.

Inspect the rendered first viewport and full page at 390 and 1440 CSS px for substantial page changes. Add 320,
768, 1024, breakpoint boundaries, short screens, and 200% zoom where layout or content may fail. Capture the same
states before and after a redesign. Check actual network and browser behavior before claiming a performance gain;
record the same route, data, build, viewport, and conditions on both sides. A static export or synthetic browser
fixture does not prove a live deployment or real provider data.

Follow the Lighthouse requirements in `AGENTS.md` for frontend changes. Audit the served production build before and
after on mobile and desktop, including authenticated overview and playground with controlled data when relevant.
Run at least three measurements per page and device under identical conditions. Save reports with the design review
and record the URL, revision, device settings, Performance, Accessibility, Best Practices, SEO, and Agentic Browsing
results, actionable findings, and regressions locally until the related changes are committed. Then record them in
the issue with the commit reference.
Use the [Lighthouse skill](https://github.com/nimajafari/lighthouse-skill/blob/main/skills/lighthouse/SKILL.md) to
measure and [Web Quality Skills](https://github.com/addyosmani/web-quality-skills) to investigate findings. A
Lighthouse score cannot establish task completion, accessibility conformance, or real-user Core Web Vitals.

Use the existing commands as they apply:

```sh
npm --prefix frontend run gallery
npm --prefix frontend run typecheck
npm --prefix frontend run build
npm --prefix frontend run test:workspace
bash scripts/test-postgres.sh --browser
```

The workspace browser suite uses the static export and synthetic API responses. It can write screenshots to a
specified output directory. For a new or changed task, add meaningful browser assertions for changed behavior,
following the mandatory test rules in `AGENTS.md`. Run broader checks for a concrete regression risk or required
gate. Manual screen inspection and automated tests provide different evidence; report both accurately.

## Record the review and handoff

For substantial design work, keep screenshots and a short review in ignored
`artifacts/design-reviews/YYYY-MM-DD-<scope>/`. Record checkout and route, journey, baseline, alternatives,
decision, state coverage, before/after views, commands and outcomes, and remaining risks. Exclude credentials and
private data. For a small fix, concise evidence in the PR or handoff is enough.

Report visual, functional, accessibility, freshness, and performance results separately where relevant. Use
**PASS** only for an observed successful check, **FAIL** for an observed defect, **BLOCKED** for an attempted check
with a concrete obstacle, and **N/A** when the check does not apply. State unattempted checks plainly. Do not claim
formal accessibility conformance or cross-browser support from the current Chrome-based tests.
