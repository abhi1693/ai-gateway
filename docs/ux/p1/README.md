# AI Gateway · P1 workspace baseline

> Historical design reference. Page titles in the saved metrics use the current product name. Layout measurements are from the original capture. See [Account and workspaces](../../../README.md#account-and-workspaces) for current navigation.

18 December 2026 · Current UI at `e2b8d26` · Decisions for design review

## Agreed direction

**Providers** is the signed-in dashboard at `/providers`. **Connections** is the inventory at `/providers/connections`. Keep the four management links in order — **Connections → Pools → Models → API tokens**. Use **Provider** for a service and **Connection** for each saved account or endpoint. Begin desktop mockups with **48 px standard rows**. Rows expand to fit wrapped content. These decisions apply to mockups and subsequent implementation. The screenshots below document the current product, including the original “Providers” label.

Preserve sign-in and registration as the visual reference. Keep the two actions, brand mark, forest and lime palette, plain language and direct hierarchy. The product has one workspace per signed-in user. No workspace switcher or admin navigation.

## Providers dashboard

**What needs my attention, and where do I go next?** Make the dashboard a useful starting point for the current workspace. Connection management has its own page. Keep the larger inventory table, search, filters, credentials and record actions there.

Proposed navigation places **Providers** above the four management links as the home destination. The logo also returns to it. Highlight only the exact dashboard route when home. On connection detail and edit pages, keep Connections highlighted. On phones put the current destination and menu trigger on one line.

| Priority | Dashboard content | Action and data source |
|---|---|---|
| First visit | “Connect your first provider” with one sentence explaining account vs endpoint. Omit empty metrics. | **Add connection** opens `/providers/connections/add`. After the first save, offer View models, then Create API token. A pool remains optional. |
| 1 · Needs attention | Show only confirmed exceptions. Examples include a token blocked by its budget, missing usage that blocks a budget or a token with no remaining connection grants. Use time and reason when available. | Link directly to the affected record. Use workspace token policy and usage data. Do not promote intentionally paused tokens to errors or infer provider health from credentials. Hide the section when there is nothing actionable. |
| 2 · Usage and next resets | For a selected connection show remaining quota for each reported window, exact reset time, information age and reported router usage today. Separate provider limits from router totals. | Use one existing usage request for the selected connection. Default to the first available connection and label it. Allow switching. Include View connection and Refresh. A missing, stale or elapsed report never implies full capacity. |
| 3 · Provider coverage | A compact line per provider, such as “OpenAI · 2 connections · 1 pool”. Include unpooled connections. | Group by provider identity from workspace data. Link counts to a filtered Connections or Pools view. Do not load every model catalog on dashboard entry. |
| 4 · Recent app activity | Show up to three tokens by last chat time, with status and a link to scope and limits. Never show a token secret. | Use existing token activity. Call it last chat rather than a successful request. If no tokens exist, show Create API token. Hide unused history. |

**Example from the synthetic workspace.** OpenAI has two connections and one pool. With personal selected, show 66% remaining in the five-hour window and 8% remaining in the weekly window. The five-hour window resets first. Keep both visible so the nearer reset cannot be mistaken for weekly recovery. Research notebook is the active client. Local evaluation is paused by choice.

**Data boundary.** The workspace query can supply membership and token status. The selected connection can supply its own usage. Workspace-wide traffic trends, health monitoring, the earliest reset across every account and a complete incident feed need additional backend data. Omit those claims from the first preview. Never sum quota percentages, duplicate pooled traffic or perform inference to populate this page.

**Review checks.** A returning user can inspect one quota immediately and open the full inventory in one click. A user with no connection sees one setup action. A failed usage request leaves the rest of the dashboard usable. Test a single local endpoint with no quota headers, a mixed workspace and a workspace with no actionable issues.

## Evidence and priorities

The capture script exercised the current static export in isolated Chrome at 1440 × 1024 and 390 × 844 CSS pixels. It captured 25 checkpoints per width covering all 16 signed-in route patterns and the public entry screen. Checkpoints 11 and 16 deliberately revisit the same pool through navigation and direct entry. All account data and responses are synthetic.

| List | First row on desktop | First row on phone | Desktop first row height | Phone table overflow |
|---|---:|---:|---:|---:|
| Connections · 07 | 376 px | 514 px | 69 px | 309 px |
| Pools · 14 | 376 px | 514 px | 67 px | 177 px |
| Models · 08 | 376 px | 571 px | 67 px | 285 px |
| API tokens · 20 | 376 px | 489 px | 67 px | 292 px |

First row means its top edge measured from the document top. Overflow measures the table scroll area beyond its visible width. The documents fit the viewport. On the phone, the sticky actions can obscure values and the navigation wraps to a second line. At 390 px the empty Connections table alone has 143 px of horizontal overflow.

1. **Make routing consequences clear.** In 10, the direct connection allows web search. Both routes appear beside one “Allowed” summary. In 11, the pool blocks it. Users should see both effective outcomes beside their respective routes. Keep provider support and token restrictions separate from feature permissions.
2. **Make connection identity visible.** In 07 and 08, two accounts share a service and model. In 09, the filter called Provider selects an account. Use the connection name first, provider and method second. Keep access visible alongside the identity on phones.
3. **Put work above decoration.** In 01, the empty workspace offers sorting and pagination without any records. In 05, View models follows usage and settings. Use one empty-state action and show the next step immediately after connecting. Keep usage prominent for returning users.
4. **Separate safe actions from destructive ones.** In 07 and 20, edit and destructive icons compete for space. In 24, the consequence is meaningful. Keep the consequence, name the action and return focus to the trigger. The current confirmation handler closes before the mutation resolves. Cover rejection and focus recovery in implementation tests.

## First connection · 01–06

Begin after sign-in with no connections. The public sign-in baseline is 00. External authentication is outside this walkthrough.

1. Select **Add provider** on the empty list.
2. Choose **OpenAI** from hosted services.
3. Select **API key** instead of the subscription option.
4. Keep the suggested name and HTTPS address, enter the synthetic value and select **Connect OpenAI**. The harness intercepts this POST and returns a simulated success.
5. On connection detail, select **View models**. Check that the list is filtered to `openai` and shows the discovered model.

Baseline cost is five button or link activations and one field entry. The service and authentication choices matter. Preserve them when there is a genuine choice. The first review should show how a person discovers the next action without reading every setting.

## Returning user · 07–11

Start with five connections, including two ChatGPT accounts called personal and research. Both report the same model. Access is disabled on research. The two accounts share the openai pool.

1. Open **Models**.
2. Select **personal** in the current provider filter.
3. Open **gpt-6.3-astra**. The page displays `provider/personal/gpt-6.3-astra` and `pool/openai/gpt-6.3-astra`. The route values currently require manual text selection.
4. Open **Pools** and then **openai** to check the pool policy. Web search is blocked through this pool.

The route is visible after three selection actions. Confirming the pool override takes two more. The design target is to show both route-specific permissions on the model detail page with individual Copy actions. Keep protocol strings exact, even when UI labels change.

## Vocabulary for components and copy

| Concept | Use in the workspace | Example or constraint |
|---|---|---|
| Workspace | The signed-in user's configuration and access boundary | Workspace ID belongs in account utilities. |
| Provider | The upstream service or software | OpenAI, Groq, Ollama. “Choose a provider” is correct in the chooser. |
| Connection | One saved account or endpoint | personal, research, lab. Filters listing these names say Connection. |
| Authentication | How the connection signs in | ChatGPT subscription, API key, OAuth, No key. Explain unfamiliar methods at selection. |
| API key | A credential used with a provider | Enter it when connecting. Never display a saved key. |
| API token | A secret issued by AI Gateway to an application | Create, Pause, Resume, Rotate, Revoke. Explain replacement before rotating. |
| Pool | A named set of compatible connections | openai. Removing a pool leaves its members available directly. |
| Model ID | The exact provider-supplied identifier | gpt-6.3-astra. A provider default requires an explicit provider signal. |
| Direct route / Pool route | A client-ready string containing the destination and model ID | Preserve the literal prefixes `provider/` and `pool/`. Keep `X-AI-Provider` unchanged. |
| Access rule | Whether a model is enabled on one connection | Enabled or Disabled. Reset rule restores automatic access. |
| Feature permission | A setting and its effective result | Inherit, Allow, Block. Show the source. A pool block wins on that route. |
| Usage / Budget | Provider allowance versus the application's configured cap | Remaining quota and reset in local time. Mark router totals and budget boundaries in UTC. Unknown is distinct from zero. |
| Reset credits | Earned credits available for a provider reset | Reading usage never spends credits. |

## Route and action map

The proposed workspace has 17 signed-in route patterns. The dashboard stands alone. Each management base retains its list, `/add`, `/[id]` and `/[id]/edit` pages. Use the record name on details and include the connection beside a model ID. Keep destructive confirmations in dialogs.

| Destination | Base | List action | Detail and edit | Destructive action |
|---|---|---|---|---|
| Connections | /providers/connections | Add connection | View models, Edit connection, Reconnect where supported | Disconnect, with the connection name in the dialog |
| Pools | /pools | Create pool | Inspect members, Edit pool | Delete pool |
| Models | /models | Add rule | Copy route, Edit rule | Reset rule |
| API tokens | /tokens | Create API token | Inspect scope, Edit token, Pause or Resume, Rotate | Revoke token |

**Proposed connection URLs**

| Purpose | Current baseline | Target |
|---|---|---|
| Dashboard | No dashboard | `/providers` |
| List | `/providers` | `/providers/connections` |
| Add | `/providers/add` | `/providers/connections/add` |
| Detail | `/providers/[id]` | `/providers/connections/[id]` |
| Edit | `/providers/[id]/edit` | `/providers/connections/[id]/edit` |

Keep `/pools`, `/models` and `/tokens` as they are. Nesting the three child pages under Connections is the proposed convention. The dashboard and list paths are confirmed.

**Routing handoff.** Keep the signed-in redirect to `/providers`. Register protected FastAPI export paths for the dashboard and Connections before matching dynamic paths. Replace the fixed segment index in `recordId()` with route-aware ID handling. Update create, rename, disconnect, back links, empty states and provider authorization failure destinations together. Verify refresh, direct entry and unauthenticated redirects for every new URL. Preserve API and OIDC callback URLs, the `?provider=` model filter and exact inference identifiers. The baseline recorder intentionally keeps the old paths.

## Component handoff

- **Foundations.** Capture existing sign-in colors and type first. Define a 48 px minimum for standard desktop rows. Avoid fixed heights and clipped names. A proposed 44 px touch target should be verified separately on phones.
- **Atoms.** Give the app ownership of Button, IconButton, Link, Label, Image, Icon, Input, Select, Checkbox, Text, Code, Progress and Badge. A source inventory found 30 button tags, 27 labels, 21 inputs, 17 anchors, nine selects and one image. These are occurrences, not distinct designs.
- **Molecules.** Field handles labels, hints and errors. ProviderIdentity pairs the logo and service. ConnectionIdentity leads with a saved name. CopyField preserves exact route text. Distinguish Select, searchable Combobox and command Menu.
- **Organisms.** Give DataTable a compact phone presentation driven by the same rows. FeatureMatrix must show how a result was reached. ConfirmDialog handles pending, failure and focus return. PageHeader owns the title, parent link and primary action.
- **Templates.** Preserve the authentication layout. Use one workspace frame and shared list, detail and form templates. Keep TanStack Table, generated Orval hooks and React Query in their current roles.

## Next design review

Show the Providers dashboard for a first visit and a returning user, empty and populated Connections, the provider chooser and a connection detail at both widths. Include a long connection name, unknown quota, two accounts from the same provider and a failed catalog. Review the component sheet alongside them. The sidebar color, visual treatment and specific mobile navigation remain open. Approve those screens before implementing the new UI.

Check that the first useful action is visible without scrolling, a phone user can distinguish accounts without horizontal panning, and reset times distinguish missing from expired data. Keep the sign-in reference unchanged. Test keyboard navigation, focus restoration, zoom, screen readers and touch behavior separately. Screenshots alone cannot verify those properties.

## Reproduce the baseline

Run from a checkout of the current UI with Node, Chrome and the frontend dependencies installed. The harness expects the original labels and is a baseline recorder, not a test that should force future screens to match them.

```sh
npm --prefix frontend ci
npm --prefix frontend run build
tools_dir=$(mktemp -d)
npm install --prefix "$tools_dir" --no-save playwright@1.64.1
NODE_PATH="$tools_dir/node_modules" node docs/ux/p1/capture.cjs "$tools_dir/captures"
```

The runner serves only exported files and synthetic JSON through browser interception. It rejects unexpected requests and captures an anonymous entry screen separately from simulated signed-in views. It uses a fixed clock, English locale and Asia/Kolkata time. Outputs are full-page PNG files and a metrics file for each viewport. No real registration, provider login, inference, token issuance, deletion or live user testing is included.
