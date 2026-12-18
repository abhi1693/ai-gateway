# Workspace UI

Use the controls in this directory for signed-in screens. Keep API calls, generated types, credentials and provider-specific decisions in the feature layer.

- `tokens.css` defines semantic colors, spacing, control sizes, motion and focus. `controls.css` defines shared controls. `workspace.css` handles the shell and responsive layouts.
- `atoms` exposes typed native elements. Supply a variant to Button or Link for primary, secondary, quiet and destructive actions. Use IconButton with an accessible label for icon-only commands. Set the button type explicitly inside forms.
- `molecules/fields` connects field labels, hints and errors. Use Select for short lists, Combobox for searchable choices and CopyField for read-only values. Use a separate CopyField for each secret and unmount it on dismissal.
- `organisms` provides the TanStack table and native confirmation dialog. A confirmation action resolves to an error message on failure or undefined on success. Keep the trigger mounted during the operation.
- `templates` handles page headings, navigation, mobile workspace access and sign-out. Use the Workspace controller to supply signed-in data.

## Local review

Run from the repository root with the frontend dependencies installed.

```sh
npm --prefix frontend run gallery
npm --prefix frontend run build
npm --prefix frontend run typecheck
npm --prefix frontend run test:workspace
```

The gallery command prints the path to an offline file built from the shared components. It is excluded from the application export. The browser test requires Chrome and serves the Next export through Playwright interception. It uses synthetic data and rejects unexpected requests. Pass `-- /absolute/output/path` to the test command to change the capture directory. The default location is the system temporary directory under `ai-router-workspace`.

The desktop Connections table uses a 48 px minimum row height. Smaller viewports expose a sort select and stack cells from the same table. The sidebar becomes a modal navigation drawer at 900 px. Check keyboard focus, Escape, name wrapping and error states when changing controls.
