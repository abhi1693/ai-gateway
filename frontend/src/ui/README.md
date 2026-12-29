# Account and workspace UI

Use the controls in this directory across the app. Give each component its own file, for example `TableHeader` in
`molecules/table-header.tsx`. Group feature components under `src/features` by feature. Atomic layers describe the
reusable UI, while feature components own data fetching, state, and domain decisions. Keep shared hooks and helpers in
separate modules. Keep API calls, generated types, credentials, and provider-specific decisions in the feature layer.

The layers describe what a component composes, not its size:

- `atoms` render a single control or visual primitive, such as `Input`, `Button`, or `Icon`.
- `molecules` combine primitives into one task, such as `Select`, `Combobox`, `IconButton`, or `SearchField`.
- `organisms` combine controls into a section, such as `Table`, `Sidebar`, `PageHeader`, or `Notifications`.
- `templates` arrange sections into a page layout. `WorkspaceLayout` owns the shared page shell.

An atomic layer may import its own layer or a lower one. Shared UI may use `lib` helpers but must not import
`src/features`, `src/app`, or `src/lib/api`. `frontend/tests/atomic-architecture.test.mjs` checks these boundaries
in CI.

- `tokens.css` defines semantic colors, spacing, control sizes, motion and focus. `controls.css` defines shared
  controls. `workspace.css` handles the shell and responsive layouts. `table.css` defines the shared account table
  layout. `notifications.css` styles shared toasts.
- `atoms` exposes typed controls. Supply a variant to Button or Link for primary, secondary, quiet and destructive
  actions. Use `--control` for dashboard action heights. Variants share the same label size and padding.
  `molecules` provides IconButton for commands and IconLink for navigation when only an icon is visible. Supply
  an accessible label for both. Button defaults to `type="button"`. Use `type="submit"` to submit a form. Form prevents
  navigation and passes the FormData and form element to `onSubmit`. Use Fieldset to group related inputs.
- `molecules/fields` provides Field, Checkbox, SearchField and copy controls. Use Field for labels, hints and errors.
  Use Select for form choices. It renders the shared searchable Combobox and keeps the underlying select for form
  submission. Use Combobox directly for options with icons. Opening a picker focuses its search field. Search text
  filters the list and only selecting an option sets a value. Use the signed-in catalog for model choices, including
  token-scoped discovery for inference targets. Use CopyField for read-only values. Use a separate CopyField for each
  secret and unmount it on dismissal.
- Show hints only when they help someone choose, act, or understand a consequence. Keep them next to the relevant
  control and avoid repeating the label. Leave fixes, release notes, and implementation history out of the interface.
- Use Disclosure for expandable sections. Mount Dialog while open and keep its trigger mounted so focus returns on
  dismissal. Use Confirm for actions that resolve to an error message on failure or undefined on success.
- Use `organisms/table` for all data tables. Set a column's `value` for search and sorting and `render` for custom
  cells. Mark only compact action columns with `rowAction` to keep their controls beside the title on narrow screens.
  Use `compact` to hide search and pagination for short lists. Supply a `pager` for server pagination or `pager={null}`
  for fixed-order data such as timelines. Only preformatted content such as Markdown uses TableFrame directly.
- `/` starts with **Sign in** and a **Create account** link. Keep the headline and routing illustration separate
  from the single-column form. Small screens show only the brand above the form. Clerk SDK mode uses Gateway controls and
  links to `/register`. Hosted OIDC opens the provider directly on activation. Both flows
  use the [configured identity provider](../../../README.md#sign-in-and-issue-a-token) for credentials and challenges.
- `/onboarding` is a standalone, centered form without the account or workspace shell. People without a membership
  must name their organization or accept an invitation. The first workspace is created automatically. Keep sign-out available in the form.
- `organisms` provides page headings, navigation, mobile workspace access and sign-out. `templates` arranges the shell.
  Use Account or Workspace to supply the data for that page. ScopeBar shows the header path: the organization, then the
  workspace open inside it. AccountSwitcher always offers creation and joining. Owners and admins also see organization settings. Each tab
  takes its organization from `/o/{org}` and its optional workspace from the following `/w/{workspace}`. The sidebar groups permitted pages by task within the current
  level. Switching workspaces opens a separate document, drops record IDs and keeps the current
  section where available. The workspace landing page is `/o/{org}/w/{workspace}/overview`. The avatar in the top-right corner
  opens the user menu with identity details, Profile where permitted, and Sign out for all tabs.
- Use Link, visit and replacePage with local page paths. They preserve the workspace prefix or account reporting scope.
  The generated API client derives the workspace header from this tab’s URL.
- Playground and job results share the assistant-ui message renderer and media controls. Playground uses the generated
  workspace API for discovery and history. Its streaming transport uses the same workspace binding, CSRF header and
  Orval request type. Keep prompts, files and token secrets out of links.
- Use the shared React Query polling defaults in `lib/api/polling.ts` for reports. Keep active filters and pagination
  intact when fresh rows arrive. Account Activity and workspace Overview share the same report component.
- UsageChart and Sparkline handle shared reporting visuals. Show missing metrics separately from measured zero values.

## Local review

Run from the repository root with the frontend dependencies installed.

```sh
npm --prefix frontend run gallery
npm --prefix frontend run build
npm --prefix frontend run typecheck
npm --prefix frontend run ci:test
npm --prefix frontend run test:workspace
bash scripts/test-postgres.sh --browser
```

The gallery command prints the path to an offline file built from the shared components. It is excluded from the
application export. The browser test requires Chrome and serves the Next export through Playwright interception. It uses
synthetic data and rejects unexpected requests. Pass `-- /absolute/output/path` to the test command to change the
capture directory. The default location is the system temporary directory under `ai-gateway-workspace`.

The desktop Provider accounts table uses a 48 px minimum row height. Smaller viewports expose a sort select and stack
cells from the same table. The sidebar becomes a modal navigation drawer at 900 px. Check keyboard focus, Escape, name
wrapping and error states when changing controls.
