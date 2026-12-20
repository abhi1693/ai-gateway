# Account and workspace UI

Use the controls in this directory for signed-in screens. Keep API calls, generated types, credentials and provider-specific decisions in the feature layer.

- `tokens.css` defines semantic colors, spacing, control sizes, motion and focus. `controls.css` defines shared controls. `workspace.css` handles the shell and responsive layouts.
- `atoms` exposes typed native elements. Supply a variant to Button or Link for primary, secondary, quiet and destructive actions. Use IconButton with an accessible label for icon-only commands. Set the button type explicitly inside forms.
- `molecules/fields` connects field labels, hints and errors. Use Select for form choices. It renders the shared searchable Combobox and keeps the underlying select for form submission. Use Combobox directly for options with icons. Opening a picker focuses its search field. Search text filters the list and only selecting an option sets a value. Use the signed-in catalog for model choices, including token-scoped discovery for inference targets. Use CopyField for read-only values. Use a separate CopyField for each secret and unmount it on dismissal.
- `organisms` provides the TanStack table and native confirmation dialog. Mark only compact action columns with `rowAction` to keep their controls beside the title on narrow screens. A confirmation action resolves to an error message on failure or undefined on success. Keep the trigger mounted during the operation.
- `templates` handles page headings, navigation, mobile workspace access and sign-out. Use Account or Workspace to supply the data for that page. WorkspaceSwitcher reads the current workspace from the signed-in account and URL. Switching workspaces opens a separate document, drops record IDs and keeps the current section where available. The workspace landing page is `/w/{id}/overview`. The account switcher in the footer changes the browser session for all tabs on the same origin.
- Use Link, visit and replacePage with local page paths. They preserve the workspace prefix or account reporting scope. The generated API client derives the workspace header from this tab’s URL.
- Playground and job results share the assistant-ui message renderer and media controls. Playground uses the generated workspace API for discovery and history. Its streaming transport uses the same workspace binding, CSRF header and Orval request type. Keep prompts, files and token secrets out of links.
- Use the shared React Query polling defaults in `lib/api/polling.ts` for reports. Keep active filters and pagination intact when fresh rows arrive. Account Activity and workspace Overview share the same report component.
- UsageChart and Sparkline handle shared reporting visuals. Show missing metrics separately from measured zero values.

## Local review

Run from the repository root with the frontend dependencies installed.

```sh
npm --prefix frontend run gallery
npm --prefix frontend run build
npm --prefix frontend run typecheck
npm --prefix frontend run test:workspace
bash scripts/test-postgres.sh --browser -k 'playground_browser or image_browser'
```

The gallery command prints the path to an offline file built from the shared components. It is excluded from the application export. The browser test requires Chrome and serves the Next export through Playwright interception. It uses synthetic data and rejects unexpected requests. Pass `-- /absolute/output/path` to the test command to change the capture directory. The default location is the system temporary directory under `ai-gateway-workspace`.

The desktop Provider accounts table uses a 48 px minimum row height. Smaller viewports expose a sort select and stack cells from the same table. The sidebar becomes a modal navigation drawer at 900 px. Check keyboard focus, Escape, name wrapping and error states when changing controls.
