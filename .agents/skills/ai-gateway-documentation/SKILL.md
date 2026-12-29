---
name: ai-gateway-documentation
description: Write, review, or verify AI Gateway public documentation, README instructions, Docusaurus pages, and runnable API examples. Check documentation impact for every behavioral change and release.
---

# Document AI Gateway behavior

## Inspect the benchmark before writing

Before drafting or editing public documentation, open the
[GoModel quickstart](https://gomodel.enterpilot.io/docs/getting-started/quickstart) in a browser.
Explore the sidebar, switch tabs, follow the [configuration guides](https://gomodel.enterpilot.io/docs/advanced/configuration),
and compare the [endpoint index](https://gomodel.enterpilot.io/docs/advanced/api-endpoints) with an operation
in the API Reference section. Inspect the rendered pages at desktop and mobile widths. Source text and search
previews cannot show how the navigation, examples and reading order work together.

Follow `ai-gateway-design` to inspect the corresponding local journey. For each pattern you adopt, identify the
reader problem it solves. For example, setup tabs keep alternative commands out of the main sequence, defaults
help readers decide whether to override a setting, and pairing requests with responses makes errors easier to
diagnose. Study sentence length, terminology, the amount of detail before the first action and where readers
can branch into deeper material. Adapt those decisions to AI Gateway. Never reuse GoModel's wording, screenshots,
branding, examples or product claims. If the reference is unavailable, report the missing inspection and leave
the comparison open.

## Find what changed

Identify the reader, their access, the task, and the result they can observe. Use the current checkout and the
requested scope. For a release, inspect each commit since the verified release tag and reconcile the final diff.
For local work, include staged, unstaged, and relevant untracked files.

Search for old and new route names, settings, defaults, UI labels, errors, and example values in `README.md`,
`docs/` and `examples/`. Trace links, screenshots, and setup scripts too. Update affected instructions
in the same change. Keep one authoritative description per fact and link to it. Distinguish released behavior from
pending changes. A review-only request should identify stale claims and corrections without editing.

## Establish the facts

| Claim | Evidence to inspect |
| --- | --- |
| Browser request or response | FastAPI route, dependencies and Pydantic models in `backend/`, then the matching operation and referenced schemas in `frontend/openapi.json` |
| Inference request | Registered handler, validation and routing in `backend/inference/`, applicable API schema and HTTP tests in `backend/tests/`. For chat completions start at `backend/inference/completions.py` |
| Configuration or provider default | Runtime parser, fallback and precedence, deployment overrides in `compose.yaml` or `deploy/`, and relevant `catalog/` definitions |
| Permissions and failures | Authentication and workspace or token checks, policy enforcement, exception handlers, and observed status, headers and response body |

`backend/export_openapi.py` exports the browser contract. A missing inference path there says nothing about its
availability. Distinguish the gateway endpoint from an upstream provider endpoint. Check omitted values separately
from explicit overrides. Never infer access from a visible button or errors from generic provider conventions.
If code, schema, and observed results disagree, reproduce the discrepancy and report it. Correct the source and
regenerate via the repository workflow when in scope. Leave unsupported claims out.

## Give each page one job

Open each page with one short sentence naming the task and its outcome. On the landing page and quickstart,
lead directly into the first successful request. State the minimum
prerequisites, where to obtain a scoped token and configured model ID, and which gateway URL to use. Link out
to installation when needed. Show the request, the expected status and a recognizable response field, then
how to verify success. Put product background on a linked explanation page.

- **Tutorials** guide a new reader through one working path with checkpoints and cleanup.
- **Configuration** guides cover one task, required access, the change, verification and reversal. Keep exhaustive
  setting names, units, defaults, precedence and restart requirements in a separate configuration reference.
- **API reference** groups operations by resource. Include method, path, authentication, parameters, required
  fields, constraints, response shapes and observed errors. Cover streaming and termination where applicable.
- **Troubleshooting** starts with an exact symptom or error. Give a safe diagnostic, how to interpret it, a fix,
  and a retry that demonstrates recovery. Link from the failing step.
- **Explanations** cover concepts and trade-offs independently of the steps.

Order the sidebar by reader journeys. Introduce getting started, configuration, concepts, integrations,
operations, troubleshooting and API reference where the content warrants them. Keep the tree shallow and
remove empty categories and duplicate destinations. Align page titles, sidebar labels, breadcrumbs, heading
levels and the local table of contents. Check that previous and next links follow the task sequence.

Write short, direct sentences with consistent terms and exact UI labels. For procedures, give prerequisites,
numbered actions, a practical example and an observable result. Explain consequences where they affect a
choice. End with a relevant next action. Cut generic introductions, marketing claims and repeated summaries.
Use meaningful link text. Follow `docs/sidebars.js` for the
autogenerated sections under `docs/content/documentation/`, `docs/content/providers/` and
`docs/content/api-reference/`. Check ordering and slugs when moving pages. Use relative document links and base-path-aware assets.

## Make the examples reproducible

Use `.mdx` for JSX under the site's Markdown detection settings. Import `Tabs` and `TabItem` from
`@theme/Tabs` and `@theme/TabItem`. Group equivalent **cURL**, **Python**, and **TypeScript** requests with
`groupId="language"` and consistent tab values. State dependencies and runtime versions where needed.
Use the same environment variables, request semantics and success criteria in every tab. Keep secrets out of
source and logs. Give copyable code without prompt prefixes, omissions, or hidden setup.

Test every published command exactly as shown, including setup, configuration and recovery steps, in a
disposable environment starting from the stated prerequisites. Verify the expected output or state change.
Run the actual published snippets, extracted from the page or shared with the tests. Use the disposable
PostgreSQL fixtures in `backend/tests/conftest.py` and a loopback gateway with synthetic credentials and
a seeded model. See `backend/tests/browser_support.py` for an ephemeral server and mock transport pattern.
Exercise real authentication, validation and routing. Replace external providers with deterministic fixtures
and reject unexpected outbound calls. Never send test traffic to paid providers.

For each language, check the response status and meaningful fields. Repeat with a relevant failure such as
invalid credentials, denied model access or invalid input. Verify the documented error and retry. For streams,
check events, termination and interruption. Use `bash scripts/test-postgres.sh -k '<test selector>'` with the
actual integration cases. A similar backend test alone cannot verify that a copied snippet runs.

## Choose visuals for the task

Place each visual beside the step or decision it supports. Omit decoration and redundant illustrations.

| Reader need | Treatment |
| --- | --- |
| Find a control, follow a UI workflow or recognize success | Capture the running AI Gateway UI with realistic, sanitized fixture data. Crop to the relevant controls while retaining orientation. Keep text readable and use consistent framing, borders, captions and spacing. Include useful alt text and written steps. Check metadata and refresh stale captures. |
| Understand architecture, request flow or relationships | Draw a labeled diagram from verified behavior. Explain the key relationship in text and check both themes. |
| Compare options or look up fields | Use a compact table with clear headers. Keep long paths and values legible on phones. |
| Choose among distinct tasks | Use linked cards only when their descriptions clarify which path to take. |
| Avoid a mistake | Put a concise callout before the consequential action. Keep required steps in the main sequence. |
| Run or troubleshoot a request | Use syntax highlighting, copy controls and meaningful titles where context is needed. Keep alternative languages in tabs and pair requests with status-specific outcomes. |

Use the existing Docusaurus theme, shared components and `docs/src/css/custom.css` for AI Gateway's visual
system. Keep type scale, reading width, line height, section spacing, navigation density and active states
consistent across guides and references. Prefer a shared style correction for a repeated problem.

## Check the public build

Keep plans, design records, benchmarks for internal review, and diagnostic artifacts under the Git-ignored
`artifacts/` directory. Review imports, static files and build inputs for accidental exposure. An unlisted
page can still be published. Inspect the built pages, assets and search index for internal content.

From the repository root, use the Node version required by `docs/package.json` and Chrome for Playwright.
Run these checks locally and require them in CI on changes that affect the docs or their inputs.

```sh
npm --prefix docs ci
npm --prefix docs run build
npm --prefix docs test
```

- Keep broken links, Markdown links and anchors fatal in `docs/docusaurus.config.js`. Check changed external
  destinations separately. Confirm images and downloads resolve under the configured base URL.
- Exercise the served production build in `docs/tests/`. Search for the changed topic, select the result by
  keyboard, follow sidebar and cross-page links, and check the destination and rendered content. Verify tab
  switching, code blocks and screenshots on desktop and narrow touch screens. Extend coverage for missing paths.
- Check the workflow and results for the actual revision. Report pages changed, examples and failure cases run,
  local and hosted results separately, and any missing checks. Never claim a site build executed API examples.
  Follow repository authorization rules for commits, publication and deployment.

## Compare the rendered result before completion

Review the served production pages beside the live benchmark at matching desktop and phone widths. Inspect
the first viewport and the full task in light and dark themes. Check the changed page and adjacent destinations.

1. **Information architecture** — Can a new reader find the task, identify their location and continue without
   backtracking? Check direct entry, breadcrumbs, sidebar order, section anchors and previous/next links.
2. **Editorial quality** — Follow the instructions from the stated starting state. Remove unexplained jumps,
   ambiguous terms and repeated setup. Confirm the promised result and recovery path.
3. **Visual communication** — Check each image, diagram, table and command at reading size. Confirm the reader
   can match it to the nearby instruction, switch languages and copy the complete example.
4. **Navigation** — Test search, sidebar opening and dismissal, section links and tabs by keyboard and touch.
   Check visible focus, focus return, active location and access to every tab at narrow widths.
5. **Visual polish** — Look for awkward heading wraps, clipped identifiers, crowded controls, uneven gaps,
   obscured content and page-wide horizontal scrolling. Check contrast and hierarchy in both themes.

Record concrete gaps by page, viewport, theme and reader impact. Fix in-scope defects and repeat the affected
journey. For review-only work, report the fixes needed. Keep comparison evidence outside the public build.
Report outstanding gaps explicitly. Passing automation alone does not complete this review.

## Sources

Based on [documentation-writer](https://github.com/github/awesome-copilot/blob/main/skills/documentation-writer/SKILL.md)
and [Diátaxis](https://github.com/jrajasekera/diataxis-documentation/blob/main/SKILL.md), adapted with
[Docusaurus patterns](https://github.com/agents-inc/skills/blob/main/src/skills/web-meta-framework-docusaurus/SKILL.md),
[release review](https://github.com/garrytan/gstack/blob/main/document-release/SKILL.md) and
[OpenAPI guidance](https://github.com/wshobson/agents/blob/main/plugins/documentation-generation/skills/openapi-spec-generation/SKILL.md).
