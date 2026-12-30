<p align="center">
  <a href="https://wardnai.dev"><img src="frontend/src/ui/wardn-ai.svg" width="88" alt="Wardn AI"></a>
</p>

<h1 align="center">AI Gateway</h1>

<p align="center">
  <strong>Route requests across cloud and local models through one self-hosted API.</strong><br>
  An OpenAI-compatible gateway for apps and agents by <a href="https://wardnai.dev">Wardn AI</a>
</p>

<p align="center"><a href="benchmarks/">Gateway benchmarks and raw results</a></p>

<p align="center">
  <a href="https://github.com/abhi1693/ai-gateway/actions/workflows/ci.yml"><img src="https://github.com/abhi1693/ai-gateway/actions/workflows/ci.yml/badge.svg?branch=master" alt="CI"></a>
  <a href="https://sonarcloud.io/dashboard?id=abhi1693_ai-gateway"><img src="https://sonarcloud.io/api/project_badges/measure?project=abhi1693_ai-gateway&amp;metric=alert_status" alt="Sonar Quality Gate"></a>
  <a href="https://sonarcloud.io/dashboard?id=abhi1693_ai-gateway"><img src="https://sonarcloud.io/api/project_badges/measure?project=abhi1693_ai-gateway&amp;metric=security_rating" alt="Sonar Security"></a>
  <a href="https://sonarcloud.io/dashboard?id=abhi1693_ai-gateway"><img src="https://sonarcloud.io/api/project_badges/measure?project=abhi1693_ai-gateway&amp;metric=reliability_rating" alt="Sonar Reliability"></a>
  <a href="https://sonarcloud.io/dashboard?id=abhi1693_ai-gateway"><img src="https://sonarcloud.io/api/project_badges/measure?project=abhi1693_ai-gateway&amp;metric=sqale_rating" alt="Sonar Maintainability"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#python">Python example</a> ·
  <a href="#supported-providers">Supported providers</a> ·
  <a href="#configuration-and-examples">Configuration and examples</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="SECURITY.md">Security</a> ·
  <a href="ACCESSIBILITY.md">Accessibility</a> ·
  <a href="LICENSE">License</a>
</p>

Give your application a stable model name like `research`. Change the model behind it, add a fallback provider or set a spending limit without redeploying the app.

[![AI Gateway Activity dashboard showing requests, token usage, spend, cache hits and model comparisons](.github/assets/activity.png)](.github/assets/activity.png)

## One model name, multiple providers

In AI Gateway, `research` is a **workspace alias**. It can point to a single model, a group of accounts or another alias. For example, you can balance requests across two local servers and use a cloud provider only when both are unavailable.

```mermaid
flowchart LR
    app["App or agent"] --> research["research"]
    research -->|Primary| pool["Local · round-robin"]
    pool --> a["Ollama A"]
    pool --> b["Ollama B"]
    research -->|Fallback| cloud["OpenAI"]
```

The client sends the same request either way. Open **Logs** to see which model answered, what it cost and why the gateway retried. For workloads that must stay local, keep every target local.

## Quick start

Already running AI Gateway? [Connect a provider](#2-connect-a-provider) or try the [Python example](#python).

For a fresh installation, you'll need Docker Compose v2 with Watch support, OpenSSL, an HTTPS OpenID Connect (OIDC) issuer and access to a chat model. [Upgrading an existing installation?](#start-locally) Keep your existing `.env`.

### 1. Start the gateway

```sh
git clone https://github.com/abhi1693/ai-gateway.git
cd ai-gateway
install -m 600 .env.example .env
```

Choose ZITADEL, Clerk or Better Auth. For Gateway forms with Clerk set `AUTH_PROVIDER=clerk`, `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY` on the router. Leave the OIDC issuer and client credentials empty. For hosted sign-in, register an OIDC client for the authorization code flow with PKCE S256 and allow `http://localhost:4501/auth/callback` for local use. If your provider requires HTTPS for web clients, set `OIDC_ORIGIN` to your HTTPS origin and register its `/auth/callback` URL instead.

Fill in these values in `.env`.

| Setting | Value |
| --- | --- |
| `AUTH_PROVIDER` | One of `zitadel` (default), `clerk` or `better-auth` |
| `OIDC_ISSUER` | Your issuer's HTTPS URL |
| `OIDC_CLIENT_ID` | The client ID from your identity provider |
| `OIDC_CLIENT_SECRET` | Only for confidential clients. Leave blank for public clients. |
| `DB_PASSWORD` | Output of `openssl rand -hex 32` |
| `CREDENTIAL_ENCRYPTION_KEY` | Output of `openssl rand -base64 32 \| tr '+/' '-_'` |

Back up the encryption key separately. Losing it makes stored provider credentials unreadable.

```sh
docker compose up --build --watch
```

Once migrations finish and the router starts, open [AI Gateway](http://localhost:4501/) and choose **Create account**. After registration, name your organization. Choose **Create organization** to create the default workspace and continue to provider selection.

### 2. Connect a provider

1. Choose your provider and follow the connection prompts. Connecting opens **Overview**. If you choose **Skip for now**, select **Resume setup** on **Overview** to return. You can edit advanced settings and add more connections under **Provider accounts**.
2. Under **Aliases → Add alias**, name the alias `research`, choose **Published** access and select **Direct** routing. Pick your account and a chat model, then save.
3. Under **API tokens → Add token**, create a token with access to the alias. Copy it now and set it as `API_TOKEN` in a second terminal.

### 3. Send your first request

This sends a real prompt and may incur provider charges.

```sh
curl -sS http://localhost:4501/v1/chat/completions \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -H "X-AI-Trace: true" \
  -d '{"model":"research","messages":[{"role":"user","content":"Why does the Moon have phases? Answer in one sentence."}]}'
```

Look for the answer in `choices[0].message.content`. The response keeps `research` as the model name. Check `routing.attempts` to see which model actually answered.

### Python

With the `openai` package installed, use the same workspace token and alias. The SDK sends requests to the gateway, which holds the provider credentials.

```python
import os

from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:4501/v1",
    api_key=os.environ["API_TOKEN"],
)

response = client.chat.completions.create(
    model="research",
    messages=[{"role": "user", "content": "Why does the Moon have phases?"}],
)
print(response.choices[0].message.content)
```

Try changing the target in **Aliases** and rerun the example. To check a request without paying for inference, use [preflight](#one-alias-per-workload).

## Supported providers

| Connection | Providers |
| --- | --- |
| Hosted models | OpenAI, Anthropic, Google Gemini, xAI, DeepSeek, Groq, Mistral AI, OpenRouter, Fireworks AI, Together AI |
| Local and self-hosted models | Ollama, vLLM, LM Studio |
| Decision models | TypeSafe |

Available features vary by provider and model. See the [provider catalog](#provider-catalog) for authentication options and [network settings](#networking-and-secrets) before connecting a private endpoint.

Beyond chat, AI Gateway supports embeddings, images, audio, video, background jobs and isolated Codex workers. Use [capability discovery](#capability-discovery) to find models for your workload.

## Routing, costs and reliability

| Goal | How it works |
| --- | --- |
| Keep requests flowing during an outage | [Fail over](#provider-failover) to another account or model and pause unhealthy targets. |
| Route simple and complex tasks differently | [Classify requests](#intent-routing) and reuse routing rules through nested aliases. |
| Control spending | [Track or enforce budgets](#costs-and-budgets) and limit attempts, tokens and time per request. |
| Check answers before delivery | [Validate a quote](#one-alias-per-workload) against the source text and retry with a second model if the check fails. |
| Reuse repeated answers | Enable [exact response caching](#response-and-prompt-caching) for a specific alias. |
| Understand a slow or expensive answer | [Follow the trace](#monitoring) through model selection, retries, validation and delivery. |
| Test a change before switching models | [Replay a dataset](#compare-policies-with-a-replay-dataset) against different policies and compare results. |

## Configuration and examples

Expand a topic for setup instructions, API examples and troubleshooting.

<details>
<summary><strong>Compose settings, migrations and upgrades</strong></summary>

## Start locally

For a new installation, follow the [quick start](#quick-start). To update the remote in an existing checkout, run `git remote set-url origin https://github.com/abhi1693/ai-gateway`.

**Upgrading an existing installation**

Keep your existing `.env`, including `PGUSER`, `PGDATABASE`, database password and encryption key. Before moving the checkout, find the project name in `docker compose ls` and set `COMPOSE_PROJECT_NAME` to that name in `.env`. Compose uses it to find the existing PostgreSQL and account volumes. Volumes created with PostgreSQL 18 need a dump and restore. Set `AI_GATEWAY_IMAGE` if you use a custom image. The default local tag is `ai-gateway:local`.

**Deployment settings**

* Use `OIDC_EXTRA_SCOPES` for provider-specific routing on both sign-in and registration. It accepts a JSON array of scope names. For example, ZITADEL accepts `["urn:zitadel:iam:org:id:<organization-id>"]`. The router always requests `openid`, `profile` and `email`.
* All built-in providers are available in **Provider accounts**. Each user connects their own credentials. Local servers still require private network approval.

**Check startup**

Run `docker compose up --build --watch` from the repository root for local development. Compose automatically loads an optional `compose.override.yaml`. It waits for PostgreSQL, runs the one-shot migration, then starts the router and worker. The migration container should exit with code 0.

Changes to backend code, migrations, frontend source or the Dockerfile rebuild the shared application image. Compose reruns the migration check before starting either application service. If migration fails, check `docker compose logs migrate`, correct the migration and save it again. Check `docker compose ps -a` for the router and worker. A container restart alone skips dependencies.

Run one watcher at a time. Use Ctrl+C to stop the attached stack. For a deployment or upgrade without file watching, use `docker compose up --build`.

</details>

<details>
<summary><strong>Sign-in, workspaces and API tokens</strong></summary>

## Sign in and issue a token

[Configure one identity provider](#1-start-the-gateway) for the installation. Open [AI Gateway](http://localhost:4501/) and choose **Sign in** for an existing account or **Create account** to register. The provider supplies the current sign-in methods, required fields and verification steps. Enable self-registration there if you want people to create new identities.

Sign-in alone cannot register a new gateway account. The router records the choice and any public invitation ID in a single-use login flow. A new member can join an invited organization directly or create their own before opening a workspace.

Sessions use an HttpOnly cookie and a PostgreSQL record. They survive a router restart and end on sign-out, after eight hours, or when the ID token expires, whichever comes first. Each browser origin has its own session. Changing the provider, issuer, client ID, public or confidential mode, or requested scopes requires a fresh sign-in.

After editing Compose or `.env`, stop the old Watch process and restart `docker compose up --build --watch`. A running watcher may recreate containers from the configuration it loaded at startup. Recreating only the router leaves that watcher unchanged.


## Account and workspaces

A browser holds one sign-in at a time. Open your avatar in the top-right corner to see your name and email or **Sign out**. Owners, admins and members can also open **Profile** there. Signing out ends the session in every open tab, and signing in as someone else replaces it. Provider credentials, API tokens and workspaces stay in place.

### Organizations and members

After registration, [onboarding](http://localhost:4501/onboarding) asks you to create or join an organization. You must finish this step before opening account or workspace pages. If you sign out first, you’ll return to this step the next time you sign in.

* Enter an organization name of up to 80 characters and choose **Create organization**. The gateway creates **Default workspace** automatically. You start as the only member and owner. You can invite people later from **Members**.
* If you have an invitation link, open it and sign in or register with the matching verified email. Review the organization and role, then choose **Join organization**. For a one-time invitation code, choose **Join with a code**. Joining opens the organization’s workspaces without creating another organization.

Each organization has its own workspaces, API tokens, provider connections, cache defaults, costs and budgets. If you leave or lose access to your last organization, you’ll return to onboarding.

Open the organization menu next to the organization name in the header to switch organizations, **Create organization** or **Join with a code**. Creating an organization gives it an empty default workspace. Your existing workspaces stay where they are. Each tab keeps its own selection.

Owners and admins can open **Organization settings** from this menu or choose **Settings** in the **Organization** section of the sidebar. Here you can copy the organization ID or choose **Rename organization**. Renaming preserves organization and workspace IDs.

### Invite people to an organization

1. Open **Members** in the organization you want people to join.
2. Choose **Invite people** and select a role. Access covers every workspace in the organization. Members can see each other’s names, verified email addresses and roles.
3. To invite a specific person, enter their email and send them the link. Otherwise send the one-time code privately. Anyone with the code can use it during onboarding or choose **Join with a code** in the organization menu.

AI Gateway does not send email. Invitations work once and expire after seven days. Owners and admins can revoke pending invitations within their authority. Changing or removing a member’s role withdraws invitations they sent.

| Role | Access |
| --- | --- |
| Owner | Manage the entire organization, including admins, other owners and ownership transfers. |
| Admin | Configure workspaces, providers, aliases, tokens, cache settings and budgets. Manage members and billing contacts. View audit history. |
| Member | View workspace configuration, activity, logs and costs. Use the Playground. Saved job results and cached answers are restricted to owners and admins. |
| Billing | View the member directory and costs, export calls and manage budgets. Workspace content and request logs stay private. |

The Billing role manages spending limits on provider usage. AI Gateway has no subscription or payment requirement for teams or self-hosted accounts.

Each organization must keep at least one owner. On **Members**, use **Transfer ownership** beside another person to make them an owner and become an admin yourself. You can then leave.

Removing a member ends their access on the next request. API tokens belong to the workspace and keep working when a member leaves. Rotate or revoke any credentials they may have copied.

Playground chats, cached answers and background responses are private to the author. Other members, including owners, cannot open these responses through Caching, Jobs or a shared API token. The team's cost report still includes the usage.

### Audit history

Owners and admins can open **Audit history** to review changes to the current account, newest first. It records account creation, membership and invitation changes, ownership transfers, workspace changes, provider and token management, aliases, cache settings, budgets, cost corrections and statement comparisons. Entries identify the person and target at the time of the change. They remain available after a member leaves or a workspace is deleted. The history excludes invitation codes, credentials, prompts and responses. It starts when organization support is installed.

Browser requests under `/api/account` select an account using `X-Account-ID` or the workspace in `X-Workspace-ID`. If both are present the account header takes precedence. With neither, requests use the earliest organization membership. Routes under `/api/accounts/{account_id}` check membership of the account in the path. The server checks the caller’s role and requires the session’s CSRF token and origin for writes.

### Workspaces

Browser URLs use the organization’s public ID. Copying the URL into another tab keeps the same organization and workspace. A resource list ends with its collection name, creation uses `/add`, a record uses `/<id>`, and editing uses `/<id>/edit`. For example, a workspace is created at `/o/<org-id>/workspaces/add` and edited at `/o/<org-id>/workspaces/<workspace-id>/edit`. Its API tokens are managed under `/o/<org-id>/w/<workspace-id>/tokens`. These are browser paths. API clients continue to use their existing endpoints.

After sign-in, **Workspaces** at `/o/<org-id>/workspaces` lists the workspaces in the selected account. Each new organization starts with one default workspace.

* Choose **New workspace** and enter a name (1–80 characters) and optional description (up to 500 characters). Names are unique within your account, ignoring case. A new workspace starts empty with its own provider credentials, tokens and aliases.
* Select a name to open **Overview**. The spend column opens the workspace’s current UTC month in Costs. Use the sidebar selector to change workspaces or return to the account. Switching keeps the section and clears record IDs and filters. Tabs can stay in different workspaces at the same time.
* Choose **Edit** in Workspaces to update the name or description and copy the workspace ID. Use the star to set the default and place it first. Changing the default leaves open tabs and API tokens in their original workspace.
* To **Delete** a workspace, make a different workspace the default, finish active requests, finish or cancel queued jobs, cancel device sign-ins and disconnect ChatGPT subscriptions. Type the current name to confirm. Deletion permanently removes tokens, Playground chats and attachments, job results and individual call records. The account keeps [cost summaries](#costs-and-budgets) and audit history. Revoke provider-side credentials separately if needed.
* **Profile** shows usage and the API token inventory across your workspaces. Your name and verified email appear when supplied by your sign-in provider. Open a token to manage it in its own workspace. The inventory never exposes provider secrets or token values.

The browser derives `X-Workspace-ID` from the page URL for every `/api/workspace` request. The server checks it against the signed-in identity. Provider sign-in callbacks use the workspace recorded when authorization began. `/api/account` is session-only. Applications keep using `/v1` with their existing workspace-bound bearer token.

## Provider accounts

Workspace **Overview** shows usage, models, API tokens and request outcomes. **Provider accounts** groups saved accounts and available sign-in methods by provider. Open a provider to see its accounts and supported models. Open an account for its settings, models, usage and any reported quota or reset time.

1. Under **Provider accounts**, choose a provider by name and icon. OpenAI offers OAuth for ChatGPT subscriptions and API keys for API billing. xAI offers Grok device authorization and API keys. Gemini offers Google OAuth when configured and API keys. Choose **Add account** and give it a unique name. For a local server, enter its API base URL and leave the key blank for keyless access. Hosted provider URLs are fixed.
2. Open **Models → Workspace models** to filter discovered IDs and create or update access rules. Deleting a rule restores default access. Catalog entries remain controlled by the provider.
3. Under **API tokens → Add token**, create a token and copy it once to your client’s secret store. Edit permissions, pause, resume, rotate or revoke it from the token details page. Rotation immediately invalidates the previous secret and keeps permissions and usage. PostgreSQL stores its digest. Use a separate token per client.

**Test connection** lists accessible models without sending a prompt or saving the form. A successful connection can return zero models. For OAuth, finish signing in first. On edit, a blank API key keeps the stored credential. Changing the endpoint requires a new key or explicitly removing the saved key on a provider that supports keyless access.

To rename a provider account, open **Edit**, change **Account name**, then select **Save changes**. This saves the name and settings together without requiring another sign-in. Aliases, project pins, model rules and token grants follow the new name. Update applications that use the old name in `<account>/<model>` or `X-AI-Provider`.

</details>

<details>
<summary><strong>Provider catalog and authentication</strong></summary>

## Provider catalog

The native SDK endpoints accept OpenAI Responses at `POST /v1/responses` and Anthropic Messages at `POST /v1/messages` for direct connections. For Responses, use a compatible direct model or a published workspace alias. The gateway chooses the transport for each attempt and applies the alias’s failover rules. Set `stream=True` to receive Responses events when the model and policy allow streaming. To count input tokens before generation, use `POST /v1/responses/input_tokens` or `POST /v1/messages/count_tokens`.

The picker lists every built-in provider. Adding an account requires credentials or a configured keyless service. OAuth options that require client credentials appear only when configured.

| ID | Provider | Authentication | API base |
| --- | --- | --- | --- |
| `openai` | OpenAI | ChatGPT device login or API key | `https://api.openai.com/v1` for keys |
| `anthropic` | Anthropic (Claude) | Workspace API key | `https://api.anthropic.com/v1` |
| `gemini` | Google Gemini | API key or configured Google OAuth | `https://generativelanguage.googleapis.com/v1beta/openai` |
| `xai` | xAI | Device login or API key | `https://api.x.ai/v1` for keys |
| `deepseek` | DeepSeek | API key | `https://api.deepseek.com` |
| `groq` | Groq | API key | `https://api.groq.com/openai/v1` |
| `mistral` | Mistral AI | API key | `https://api.mistral.ai/v1` |
| `openrouter` | OpenRouter | OAuth with PKCE or API key | `https://openrouter.ai/api/v1` |
| `fireworks` | Fireworks AI | API key | `https://api.fireworks.ai/inference/v1` |
| `together` | Together AI | API key | `https://api.together.ai/v1` |
| `typesafe` | TypeSafe (Jev decisions) | API key | `https://api.typesafe.ai/v1` |
| `ollama` | Ollama | Keyless or API key | Editable, e.g. `http://ollama:11434/v1` |
| `vllm` | vLLM | Keyless or API key | Editable, e.g. `http://vllm:8000/v1` |
| `lmstudio` | LM Studio | Keyless or API key | Editable, e.g. `http://host.docker.internal:1234/v1` |

For OpenAI API keys, the gateway lists models through `GET /v1/models`. It sends ordinary [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) with `max_completion_tokens`. [GPT-5.5 Pro](https://developers.openai.com/api/docs/models/gpt-5.5-pro) uses `POST /v1/responses` with `max_output_tokens` and `store: false`. Use non-streaming requests and choose medium, high or xhigh reasoning effort. The gateway’s batch adapter currently handles Chat Completions only.

In **Provider accounts → Anthropic (Claude) → Add account**, enter a [workspace-scoped Developer API key](https://platform.claude.com/docs/en/manage-claude/api-keys). Organization-scoped keys require a workspace header that this adapter does not send. [Claude Pro and Max subscriptions](https://code.claude.com/docs/en/legal-and-compliance) do not authorize gateway inference. Anthropic bills API usage separately.

Choose an ID from the gateway’s `GET /v1/models` and send it to `POST /v1/chat/completions`. The gateway translates the request to [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create) at `POST https://api.anthropic.com/v1/messages` and translates replies and streams back to Chat Completions.

Put system and developer instructions first. Claude accepts text and images. Use `json_schema` for structured output. On models that advertise adaptive thinking, use a listed `reasoning_effort`. The gateway omits private thinking blocks from replies. [API version 2026-10-21](https://platform.claude.com/docs/en/api/migration-2026-10-21) excludes sampling controls such as `temperature` and `top_p`.

Direct Claude chat requests can include function definitions in `tools`. Your client executes the requested functions. Send the definitions again with the assistant’s `tool_calls` and a `role: "tool"` result for each matching `tool_call_id`. For models that [reject forced tool calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/implement-tool-use), leave out `tool_choice` or use `"auto"`. Aliases and jobs do not accept client tools.

OpenAI device login is independently available. For [OpenRouter PKCE](https://openrouter.ai/docs/guides/overview/auth/oauth), choose **Provider accounts → OpenRouter → Add with OAuth**. Enter an account name and select **Continue with OpenRouter**. Choose a credit limit and expiry when approving the key.

- On HTTPS, `http://localhost` and `http://127.0.0.1`, OpenRouter redirects to `/auth/providers/openrouter/callback` on your signed-in origin.
- On other HTTP addresses, including LAN IPs, select **Authorize on OpenRouter**. Approve in the new tab, then paste the one-time authorization code into the original tab and select **Connect account** within 10 minutes. The router omits the private callback URL. Use HTTPS for shared networks because HTTP leaves the browser session unencrypted.

Starting again replaces the pending authorization. The backend keeps the PKCE verifier, exchanges the code once and encrypts the resulting API key. Reconnect to replace an expired grant. Revoke unused keys on OpenRouter after reconnecting or disconnecting. OAuth and API key connections use [the account-filtered catalog](https://openrouter.ai/docs/api/api-reference/models/list-models-filtered-by-user-provider-preferences-privacy-settings-and-guardrails).

In **Provider accounts**, hosted providers have a read-only API base URL. Omit `base_url` when creating or updating these accounts through the API. A different URL returns HTTP 422. OAuth and subscription endpoints stay fixed.

For Ollama, vLLM and LM Studio, you can enter or change the URL on each account, including when the operator prefills it through `LOCAL_PROVIDER_URLS`. Use an address reachable from the router container and include the API version path when needed. The router appends the catalog and inference paths. API keys require HTTPS. Changing the URL on a keyed account requires entering a new key.

Public endpoints require HTTPS. For private servers, approve only the inference hosts, host and port pairs, or subnets that every workspace may use. For example, set the following in `.env` and recreate the router.

```dotenv
PROVIDER_PRIVATE_HOSTS=["ollama:11434","vllm:8000","host.docker.internal:1234","inference.lan:8080","192.168.20.0/24"]
```

An exact URL in `LOCAL_PROVIDER_URLS` also approves that private endpoint. Plain HTTP requires a keyless connection on a private network. Use a Docker service name or a LAN address instead of localhost. User-entered URLs are checked on each request, including DNS resolution. The router blocks loopback, link-local metadata, and reserved infrastructure ports. Keep network egress rules in place as an additional boundary.

</details>

<details>
<summary><strong>Model discovery, speech and embeddings</strong></summary>

### Connection usage

Open **Provider accounts → provider → account name** to see **Workspace usage** and **Account limits**. The page refreshes every minute while visible. ChatGPT subscriptions show account-wide limits, remaining percentages, reset times in your local time zone and available reset credits when reported. The read-only lookup is cached for 15 seconds and never starts a turn or spends credits. HTTP connections show the latest reported request and token limits from supported rate-limit headers on chat responses, including the model and observation time. After a reset, wait for a new report before relying on the remaining amount.

In workspace **Budgets → New budget**, set **Applies to** to **Subscription**. Choose a ChatGPT connection and enter a percentage from 1 to 100 for each reported window you want to limit. Choose **Track only** to display usage without changing routing, or **Enforce** to stop new turns at that percentage. Each window has its own policy. New windows default to tracking. Leave a field blank to remove the cap. Models on the same connection share limits. If several windows have the same duration, the first to reach the cap stops the connection.

When an enforced limit is reached, aliases can use another eligible target. Direct requests return HTTP 429 with a retry delay. Capped connections skip automatic reset credits and pause if the gateway cannot confirm usage. A fresh report below the limits restores access. Leave headroom for concurrent requests, delayed provider reports and use outside the gateway.

Connection totals count dispatched calls, including failures, internal calls, streams and alias calls attributed to the selected account. Today and this month use UTC. Missing token reports are tracked separately. Native WebSocket sessions and calls spanning a workspace configuration revision are excluded from connection counters. Token accounting continues independently. Renaming preserves these counters and disconnecting removes them. The separate Costs report retains recorded charges against the original provider account ID through renames and disconnects.

### Choosing a model

Call a provider account directly with `<account>/<model>`, for example `mummy/gpt-6.3-astra`. Only the first slash separates the account from the upstream ID. A request for `studio/google/veo-3.1-fast` sends `google/veo-3.1-fast` to the account named `studio`.

For a stable model name, [create an alias](#aliases) and send its name alone, for example `research`. Use `GET /v1/models` with the calling token to discover both kinds of IDs. Each entry includes a boolean `is_alias`. An alias can have the same name as a provider account because the direct form always includes a slash.

* Token grants, project pins, account permissions and model access still apply at every level. Internal aliases are available only through a parent. Disabled aliases cannot serve requests.
* Native Codex WebSockets connect to a single authorized subscription account. They do not resolve aliases.
* **Provider accounts → provider → Edit → Default features** sets permissions for a connection. **Models → Workspace models → Edit → Model features** overrides individual permissions for that connection and exact model ID. Choose **Inherit** to follow future changes. Feature overrides and model access rules are saved independently.
* All provider accounts allow all eight feature permissions by default, including web search. Model capabilities, explicit restrictions and token grants still apply. Request a search with `"web_search_options": {}` or use an alias configured to enable it. The router forwards this option to compatible HTTP endpoints, maps it to a hosted search tool for Grok Responses and enables live search for that Codex turn. Search can incur charges and share queries with external services.
* Disallowed feature requests return HTTP 403 before inference. Permissions cannot add capabilities missing from an upstream model or adapter. They control explicit request options. Providers may perform their own retrieval, including on search-specific models. Disable such models to exclude them. Trusted native RPC is separate from Chat Completions feature permissions.

### Capability discovery

Use authenticated `OPTIONS` to inspect a request before spending tokens. For a general contract, omit the query string. For an authorized target, pass its qualified ID exactly as you would to Chat Completions.

```sh
curl -sS -X OPTIONS -H "Authorization: Bearer $API_TOKEN" \
  'http://localhost:4501/v1/chat/completions?model=intent'
```

* `OPTIONS /v1/chat/completions` returns required fields, accepted parameters, message roles, body and project token limits, and target patterns.
* `OPTIONS /v1/chat/completions?model=mummy/gpt-6.3-astra` inspects an account and model. Use `?model=research` to inspect an alias. URL-encode IDs containing query delimiters.
* `OPTIONS /v1/models` describes catalog filters. Use `GET /v1/models` to list accessible IDs and `GET /v1/models/{model_id}` to retrieve a single model or alias.
* `OPTIONS /v1/systemone` describes the decision request and question types.

For a target, `common_parameters` lists fields permitted across the returned candidates. `common_reasoning_efforts` lists levels explicitly advertised by all of them. Omit the effort if this list is empty and you need a portable request. Each `variants` entry groups matching connection, target and model combinations. Keep parameters and levels from the same variant together. A null `reasoning_efforts` means unknown levels. An empty list means explicit levels are unavailable. `unconfirmed_features` lists permitted features without confirmed provider support.

This is a capability check. It does not reserve capacity, test a prompt, classify intent, or charge token usage. Target lookups may refresh model catalogs. Only available catalogs contribute to the result. Quotas, alias limits, prompt size, model availability and final authorization can still affect dispatch. The endpoints require a bearer token and return `Cache-Control: no-store`. They do not enable cross-origin browser access.

### Speech to text

In the Playground prompt box, select the microphone beside Send. Allow microphone access, speak, then press **Stop and transcribe**. This sends the recording for transcription and appends the text to your draft. Review it before pressing Send. Your chat target stays selected. Cancel during recording to discard the clip.

Choose a **Speech to text** entry in the existing Target picker to set the microphone model without changing the chat target. Only models and aliases available to your token and current scope appear. Select **Use automatic selection** to clear the override.

By default, dictation uses the current target if it supports transcription, then prefers a permitted alias, a model on the same provider account, or the first available transcription model. Ties use catalog order. The recording indicator shows the chosen target.

Direct microphone access requires HTTPS or localhost and a supported browser. On remote HTTP pages or browsers without direct recording, the same button opens the device recorder or audio file picker when available. Review the selected clip before pressing **Transcribe**. HTTP transfers are unencrypted. Use HTTPS for sensitive audio. Clips are limited to 5 MiB. The Playground converts decodable WebM and MP4/M4A clips to mono 16 kHz WAV when the result fits the limit. Otherwise the provider must support the original format. API clients can upload files directly to `POST /v1/audio/transcriptions`.

### Text to speech

In Playground, choose **Output format → Text to speech**, select a token and speech model or alias, then enter your script. Choose a listed voice or enter a provider voice ID. Select **Generate and play** to start playback as soon as the recording is ready. If your browser blocks automatic playback, press Play on the audio player. The script and recording stay out of chat history. Download the recording before changing targets or returning to chat.

Find a speech model or alias with `GET /v1/models?purpose=speech`. Send text and a voice to `POST /v1/audio/speech` to receive MP3 or WAV bytes. Use the same model ID and purpose on the detail endpoint to check available formats and controls.

### Embeddings

List accessible vector models and aliases with `GET /v1/models?purpose=embedding`. Pass a returned ID and one or more inputs to `POST /v1/embeddings`. Keep the same embedding model and dimensions for indexing and querying a collection.

```sh
curl http://localhost:4501/v1/embeddings \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"model":"openai/text-embedding-3-small","input":["first document","second document"],"dimensions":256}'
```

</details>

<details>
<summary><strong>Aliases, failover and a worked example</strong></summary>

### Aliases

Open **Aliases → Add alias**. Enter a name and choose the access level. In **Routing**, choose a strategy and targets. A target can be a provider account with a model from its catalog or another alias. Pin a model on a nested alias to narrow its choices. Strategies that support a whole catalog can include new models as they become available.

For example, create an internal round-robin alias for two accounts. Create a published `research` alias with that alias as its primary and a third account as its fallback. A client needs only the published name.

```sh
curl -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  http://localhost:4501/v1/chat/completions \
  -d '{"model":"research","messages":[{"role":"user","content":"Summarize this incident report."}]}'
```

Copy the model ID from the published alias. Send the name alone, without an account selector. JSON and streaming responses keep the alias as `model`. Send `X-AI-Trace: true` on a non-streaming request to inspect the actual models in `routing.attempts`. Direct calls return the upstream model ID.

* Failover starts with the primary. An unavailable target can be skipped before dispatch. Requiring the primary prevents skipping a required step. Weighted fallbacks share traffic **only when the primary cannot serve it**.
* Round-robin distributes turns across eligible targets. Weighted round-robin uses relative weights, so weights 3 and 1 mean three turns out of four for the first target when both stay eligible. PostgreSQL coordinates selections across workers. Discovery and preflight consume no turns.
* Automatic failover allows up to three provider attempts before output starts. The router skips unavailable targets and checks permissions, request features and remaining budgets on every attempt. [Configure failover](#provider-failover) separately from answer validation.
* An alias graph can have up to four levels and 512 expanded targets. Cycles are rejected even on disabled targets. Keep classifiers, evaluators, exact task rules and controlled rollouts on the entry alias. Each selected branch must fit all applicable permissions and budgets.
* Changing a child affects every parent. Remove references before deleting a child or disconnecting an account. Direct calls never use the fallback list.

| Strategy | Selection |
| --- | --- |
| Direct | One model or nested alias |
| Failover | Primary, then ordered or weighted fallbacks |
| Round-robin | Equal turns among available targets |
| Weighted round-robin | Turns proportional to the target weights |
| Controlled rollout | Compare a control and a candidate with a stable, opt-in traffic split |
| Intent | Exact task rules first, otherwise a selected classifier chooses ranking weights |
| Lowest cost | Smallest estimated base token charge |
| Fastest | Lowest local mean request duration over 24 hours |
| Highest quality | Highest available Artificial Analysis intelligence index from OpenRouter |
| Highest throughput | Most output tokens per second, including request overhead, over 24 hours |
| Balanced | Quality 30%, cost 25%, latency 20%, success rate 15%, throughput 10% |
| Custom | Choose five integer percentages totaling 100 |

Each metric is scaled between the worst and best eligible values, reversing cost and latency. Equal known values get full credit. A missing metric earns zero in a weighted strategy and excludes candidates in a single-metric strategy that needs it. Ties favor greater weighted data coverage, lower active load, then target, connection and model in lexical order. Preferring subscriptions puts eligible subscriptions ahead of other candidates before comparing scores. Subscription access counts as zero marginal API cost and still consumes quota. Aliases skip exhausted ChatGPT accounts and do not use reset credits.

Fastest and Highest throughput start without local measurements. By default, they return no match until a qualifying request supplies the metric. To start immediately, edit the alias and choose a fallback model ID. The router uses it only when no eligible candidate has the required 24-hour metric. A connection and model with only failed requests in that window cannot win either strategy. All grants, feature checks and limits apply to the fallback. Its score stays blank. The router never sends a probe to build history.

Limits are admission filters. Unknown or expired metadata cannot satisfy a configured limit. The cost estimate uses serialized request bytes plus framing as a conservative input proxy and the requested output limit or project maximum for output. A priced media request can satisfy a spending limit when its maximum charge is known. Paid Codex and hosted web search with unpredictable fees cannot satisfy an enforced USD budget. Estimates cannot enforce an actual invoice ceiling or guarantee a response deadline. Leave explicit output limits unset to allow Codex, which does not accept Chat Completions token-limit parameters.

To check a published alias, open **Evaluate**, choose a token, enter test cases and select **Check requests**. Preflight checks compatibility without running inference. Use **Open Playground** to send a prompt and inspect the answer.

### Provider failover

In **Aliases → Edit → Routing**, choose how to handle an outage. **Automatic** tries another eligible target on a connection failure, a server error (including 522 and 524), a rate limit without usage, a recognized missing model or upstream outage, or an empty reply. Changing a condition selects **Custom**. **Off** returns the selected provider's failure. Eligibility checks can still skip an unavailable target before the first call. **Require primary** restricts the route to its required step.

Requests can reach more than one provider. Enable **Retry timeouts and interrupted requests** only if a second charge is acceptable. The gateway never switches providers after sending any part of an answer. It stops on authentication failures, permission errors, ordinary invalid requests, safety refusals and exhausted budgets. A direct account/model request never switches targets.

Playground conversations and standard job continuations can stay on a successful fallback for six idle hours. API clients can opt into the same behavior with `X-AI-Session`. Send the complete message history on each API turn.

Edit an account's **Circuit breaker** to isolate failures by model or across the entire connection. By default three consecutive failures pause the affected model for 30 seconds. The next eligible request tests recovery. A failed test doubles the pause up to five minutes. Successful recovery clears it. An optional slow-call threshold counts a slow response toward the next pause while still delivering it.

### One alias per workload

Use a stable name for a recurring job and save the destination, effort, validation and budgets together. Start with **Direct** for a single model. Choose **Failover** when another target can handle the task. A target may repeat the same model at a different reasoning effort. An explicit client effort must agree with the selected step.

For example, the `extract` alias below requires a verbatim quote. If the first answer fails local checks, the second model gets one attempt. Replace `a`, `b` and the model IDs with accounts and models available in your workspace.

```json
{
  "description": "Extract a verbatim quotation from the supplied record",
  "strategy": "failover",
  "targets": [
    {"connection": "a", "model": "small", "reasoning_effort": "low"},
    {"connection": "b", "model": "large", "reasoning_effort": "high"}
  ],
  "validate_output": true,
  "output_schema": {
    "type": "object",
    "properties": {"quote": {"type": "string", "minLength": 1, "maxLength": 500}},
    "required": ["quote"],
    "additionalProperties": false
  },
  "send_schema": true,
  "checks": [{"path": "/quote", "operator": "grounded_in", "source": "/text"}],
  "max_attempts": 2,
  "escalate_on": ["schema_mismatch", "check_failed"],
  "deadline_ms": 45000,
  "max_total_tokens": 20000
}
```

Send the same body to `POST /v1/chat/completions/validate` for preflight and to `POST /v1/chat/completions` for inference. The latter can incur charges.

```sh
curl -sS -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  http://localhost:4501/v1/chat/completions/validate \
  -d '{"model":"extract","messages":[{"role":"user","content":"{\"text\":\"The meeting starts at noon.\"}"}]}'
```

Read the `valid` flag even for HTTP 200. Preflight returns eligible candidate count, whether an intent decision is needed, effective limits, delivery mode, and independent generation, validation and measurement checks. A schema issue identifies the keyword and JSON pointer. Generation compatibility at the provider stays unconfirmed. Preflight may refresh catalogs or quota information. It never submits a prompt, runs a classifier or evaluator, spends a reset credit, reserves a provider slot or charges the token budget. Invalid JSON, invalid authorization and unknown targets can still return HTTP errors. Capacity and permissions are checked again on the real request.

</details>

<details>
<summary><strong>Execution limits, version history and intent routing</strong></summary>

### Execution budgets

Open the alias and choose **Edit → Limits** to set request limits and model requirements. Set **Maximum answer attempts** under **Responses**. On aliases a client can also supply `deadline_ms`, `max_calls`, `max_tokens_per_call`, `max_total_tokens`, `max_searches` and `max_web_operations` at the top level. The smaller value applies. Router limits never go to upstream models.

| Control | Behavior |
| --- | --- |
| `deadline_ms` | Total request deadline, including discovery, classification, retries, evaluation and delivery. Expiry cancels local work and requests a Codex interrupt when the turn ID is known. An already-started stream reports failure in-band. |
| `concurrency` | Shared PostgreSQL admission limit for this alias. A full alias returns 429. |
| `max_calls` | Maximum dispatched model calls, including the classifier, answers and evaluator. A cached classification consumes no call. Before starting or escalating, the router checks for room to answer and run any mandatory evaluation. |
| `failover_attempts` | One to seven provider attempts for availability failures, including the first call. Default three. Skips before dispatch consume no attempt. |
| `max_attempts` | One to three answer attempts for validation. Validation must be enabled to escalate. |
| `max_output_tokens` | Sets the provider output parameter up to the project's limit. Excludes adapters such as Codex that reject an explicit output cap. |
| `max_tokens_per_call` and `max_total_tokens` | Check cumulative reported usage per call and across calls. Stop on excess or unknown usage. A Codex usage event can interrupt a running turn. HTTP providers may only report usage at completion. |
| `max_searches` and `max_web_operations` | Count distinct Codex search items and all web activities, including page opens and finds, across attempts. Unknown activities provisionally count as searches. A zero ceiling blocks requested search. Positive ceilings require observable web operations. |
| `quota_reserve_pct` | Require fresh quota windows with more than the requested percentage remaining. Unknown or stale quota fails this check. |
| `max_cost_usd` | Estimate the marginal token cost across model calls. Missing prices block dispatch under a cost limit. Preflight accounts for the classifier and the minimum evaluator request. The router checks the actual review payload again when the answer is available. Subscription quota is separate from dollar cost. |
| `strict_limits` | Reject a request before inference when the requested usage, monetary or hosted web ceiling can only be estimated or observed after dispatch. |

An observed limit stops further work and withholds the answer. The upstream can already have charged for the operation. A disconnected HTTP client cannot guarantee that an external provider stops processing. Token budgets span requests. Use `Retry-After` for rate limits, exhausted token budgets, provider cooldowns and reported quota windows. Delays are estimates when reset data is unavailable. Alias ceilings apply to a single request, including its internal attempts. An application coordinating several requests must track its remaining job budget.

### Comparing and restoring alias versions

**Versions** shows up to 20 saved policies. Restoring one saves a new revision and revalidates workspace references. Settings and version history contain user-entered policy text, schemas and evaluation criteria. Keep credentials and private examples out of these fields. Deleting the alias removes its versions and removes that name from explicit token grants.

Operators can keep a policy in version control. Copy the workspace ID and current revision from the app or `router-admin --workspace "$WORKSPACE" show`. `export-alias` outputs only the alias. `apply-alias` reads JSON on stdin, previews by default and refuses stale revisions. A repeated unchanged apply does not write another version.

```sh
docker compose exec -T router router-admin --workspace "$WORKSPACE" export-alias extract > extract.json
docker compose exec -T router router-admin --workspace "$WORKSPACE" apply-alias extract --revision "$REVISION" < extract.json
docker compose exec -T router router-admin --workspace "$WORKSPACE" apply-alias extract --revision "$REVISION" --apply < extract.json
```

**Controlled rollout** uses step one as the control and step two as the candidate. Additional steps are shared fallbacks. Set candidate traffic from 0% (paused) to 50%. A token-specific hash of the alias name, task and messages keeps identical requests on the same path. The percentage describes the expected share of distinct inputs. Actual traffic varies with repeated inputs. The router sends no duplicate shadow calls. The control cannot implicitly select the candidate as a fallback. An ineligible candidate can fall back to the control.

The router can hold candidate traffic back for a token when the candidate's upper 95% Wilson bound is below the control's lower bound. This uses the latest 20 eligible first attempts per arm among 500 recent executions within 30 days, scoped to the same token, grants, workspace revision and policy. A failed or retried first step counts as a rejection. Successful first steps need application feedback. Evaluation traffic is excluded. The hold is recalculated as the evidence changes. Check **Activity** for assignment and actual model results before promotion. To pause persistently, set the candidate percentage to zero. Promotion requires an explicit policy edit.

### Intent routing

Choose **Aliases → Add alias**. In **Routing**, set **Strategy** to **Intent** and select a decision provider account and model. Choose the answer connections separately. Grant the calling API token access to both the decision model and at least one answer model, including their connections. Send the usual Chat Completions request with `"model": "<name>"`.

When the latest user message contains evidence rather than a task, supply a top-level `routing_task` string (1–2048 characters, nonblank) on an Intent alias. The classifier receives this text in place of the user message, plus classification instructions. The answer model receives the original messages without the routing field. Keep answer instructions in the messages. Other aliases and direct targets reject this field.

```json
{
  "model": "intent",
  "routing_task": "Extract product details from supplied JSON evidence",
  "messages": [
    {"role": "system", "content": "Extract the product name and category as JSON."},
    {"role": "user", "content": "{\"name\":\"Example\",\"category\":\"Tools\"}"}
  ]
}
```

Without a routing task, the decision provider receives only the latest user message plus classification instructions. Jev uses four [System One](https://docs.typesafe.ai/api/system-one) noul questions in one call. Other chat models must return a JSON object of four independent probabilities. Treat these as estimates. A unique leader wins at 70% or higher. A lead of at least 20 percentage points also wins, even when the top score is below 50%. All other results use Balanced. For example, 42% routine and 8% reasoning with both other scores below 8% selects Routine. Invalid output or an unavailable classifier stops the request.

| Profile | Quality | Cost | Latency | Reliability | Throughput |
| --- | ---: | ---: | ---: | ---: | ---: |
| Reasoning | 70% | 5% | 5% | 15% | 5% |
| Research | 50% | 10% | 10% | 25% | 5% |
| Extraction | 15% | 20% | 10% | 45% | 10% |
| Routine | 0% | 45% | 30% | 10% | 15% |

For routine tasks you can choose a preferred model to break ties after scoring and data coverage. Without a matching preference, standard alphabetical order applies.

On tied scores, confirmed and allowed reasoning, web search or structured output support breaks ties for the corresponding profile before data coverage. Clients must still explicitly request these features. A classifier cannot enable them, change grants or supply a destination. The selected answer model receives the original conversation.

**Usage and privacy.** Both calls can incur charges. The alias cost limit includes estimates for decision, answer and evaluation calls. The router counts one client request, records reported token usage for each call separately and rechecks authorization and budget before answering. Chat Completions usage describes the answer. The decision provider may retain the user message under its own policies.

</details>

<details>
<summary><strong>Caching and output validation</strong></summary>

### Response and prompt caching

To cache summaries for a single alias, open **Caching** in its workspace. **Local** is ready to use. Choose **Edit** next to the alias, turn on **Use for this alias**, choose **Exact responses** and save. Send a text prompt in Playground and use **Repeat turn**. An eligible first call shows `MISS`. A repeat within the lifetime shows `HIT` and zero tokens.

| Control | Effect |
| --- | --- |
| **Account → Caching** | Set defaults for this account's current and future workspaces. |
| **Workspace → Caching → Edit defaults** | Choose the default connection, lifetime, reuse mode and policies for this workspace. |
| **Aliases → Edit → Caching** | Override response reuse, connection, mode and lifetime. Control provider prompt caching separately. |
| **Add cache** | Name an in-memory cache and set its limits. **Test cache** verifies the connection in isolation. |
| **Make default** | Move inheriting aliases to the selected connection. Explicit assignments stay in place. |
| **Clear cache** | Drop saved answers and invalidate pending writes. Keep settings and saved chats. |
| **Delete cache** | Remove the connection and its entries. A default can be replaced in the same confirmation, including **Switch to Local and delete**. Reassign explicit references first, even on internal and disabled aliases. Add a replacement if only one cache remains. |

**Selected aliases** is the initial policy for both layers. **On by default** covers eligible aliases and direct models. **Off** at the account or workspace level blocks lower-level overrides for that layer. On nested routes, a child can veto reuse, require live sharing only or shorten the lifetime. A child pinned to a different connection prevents response reuse on that branch.

**Exact responses** stores the answer for each eligible step. Matching requests on the same router can join one live generation. **Deduplicate only** shares a live generation and discards its response after delivery. Storage is isolated by workspace, token, session, request and routing policy. Sensitive text may be present in memory. Use **Off** for workflows that must generate each answer independently.

**Provider prompt caching** lets a provider reuse processing of a shared prefix while generating a new answer. Put stable instructions before changing text. The gateway adds scoped hints on supported OpenAI and OpenRouter chat endpoints. Paid prompt writes require explicit alias permission and a verifiable price for Claude through OpenRouter or native Anthropic. For [Anthropic prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching), the gateway marks the last stable system text block. A hint cannot guarantee a discount. Provider cache reads and writes are counted for each settled answer attempt, including failed validation and retries, separately from response hits. See [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching) and [OpenRouter prompt caching](https://openrouter.ai/docs/guides/best-practices/prompt-caching).

**Cached responses** shows owners and admins the workspace’s cached API answers and their own cached Playground answers, most recently used first. Search by target, provider, model, source or trace ID. Open the original trace or Playground turn, or choose **View answer** to fetch the text. The table loads metadata only. Opening or refreshing it makes no provider call, counts no hits and leaves expiry and eviction order unchanged. **Hits** counts successful replays of this entry. A refresh starts a new entry with a new trace.

**Response activity** reports completed requests on this router since startup. Hit rate is hits divided by hits plus misses. Shared requests are counted separately. Estimated savings use known charges or complete estimates only. Pricing coverage shows how many avoided calls have that information. Bypass reasons, provider prompt usage, classifier hits, evictions and expiry appear under **Costs, bypasses and provider reuse**.

#### Defaults and storage

Manage cache policies in the UI. The initial policy is **Selected aliases**, with exact response reuse for 300 seconds when enabled. Set the lifetime from 1 second to 24 hours. A hit keeps the original expiry. Account, workspace and alias edits take effect on subsequent requests and persist in PostgreSQL.

The router caps stored payloads at 256 MiB across workspaces and accepts entries up to 512 KiB. Local uses the router ceilings. Each additional connection defaults to at most 64 MiB. Limits do not reserve memory. The router evicts least recently used entries to enforce connection and process limits. Allow separate headroom for metadata and concurrent requests. Restarting a router, including a development Watch rebuild, clears its answers and counters. Each replica has its own entries, in-flight requests and manual purges. Route repeats to the same replica when testing.

Only the in-memory driver ships. [Storage contracts](backend/caching/store.py) separate `ResponseStore` from `MatchStrategy`. A future Redis driver can implement conditional writes, expiry, generation-specific deletion and scoped invalidation. The optional `InspectableStore` interface supports paginated metadata and read-only inspection. A future similarity strategy can use `EmbeddingProvider` and `VectorIndex` to find references, then verify the authoritative record and access policy. Sharing in-flight calls across routers requires a distributed [coordinator](backend/caching/coordinator.py) and invalidation. No external cache or embedding service is required.

### Predictable tasks and classification caching

Choose **Failover** for a known workflow. Add models in priority order. The first eligible model wins without a decision call. Grants, quotas, request features and alias limits still apply. A minimum intelligence index excludes missing or stale quality scores. Benchmark scores cannot guarantee correct answers.

Use an optional `task_id` of 1–96 letters, digits, underscores, hyphens or dots to select an exact rule. The ID takes precedence over `routing_task` for matching. A matching rule skips classification and uses its own model order. Unmatched requests follow the alias strategy. The ID and task hint are stripped from the answering model's request. For Intent, enable **Require a task ID or routing task** in **Routing** to keep the latest user message out of classification. If both fields are present, the classifier sees `routing_task`.

For mixed workloads, open **Task rules** on an **Intent** alias and choose **Add task rule**. For example, map `Extract product fields` to two approved model IDs in priority order. A matching `routing_task` skips classification and uses only those models. A different spelling takes the usual classification path. Intent aliases still require access to the configured classifier. Keep sensitive data out of rule names.

Set the classification cache duration to 1–86400 seconds to reuse decisions for identical explicit task strings. Zero disables classification caching. This cache stores only the classification, keyed by token, policy, workspace revision, alias and exact task. Each workspace gateway holds up to 512 entries in memory. Restarts and gateway eviction clear them. Send `X-AI-Cache: bypass` to classify afresh without replacing an entry. A hit still checks authorization, ranks current candidates and generates a fresh answer.

### Validate answers before delivery

The [Python classification example](examples/classify.py) checks the response schema and routing trace before accepting a result.

In **Responses**, **Check completion and structured output before delivery** requires a completed, nonempty answer and checks requested JSON objects or JSON schemas. **Require a completed web search** requires a completed search reported by Codex or OpenAI Responses, or usable results from SearXNG. It cannot establish whether a cited source supports a claim.

On any alias, add a top-level `validation_schema` to check JSON locally, independently of the provider's generation schema. This field never leaves the router. For example, use a provider-compatible schema in `response_format` and add this stricter local constraint.

```json
{
  "validation_schema": {
    "type": "object",
    "required": ["angle"],
    "properties": {"angle": {"type": "string", "maxLength": 500}}
  }
}
```

The local validator accepts a bounded JSON Schema subset with object, array, type, required, enum, const, numeric and length constraints. It supports local `#/$defs/name` and `#/definitions/name` references, `anyOf`, `oneOf`, `allOf` and a portable subset of patterns compiled with the Rust regex engine. Remote, unresolved and recursive references, backreferences and lookarounds are refused. Limits include 8,192 schema bytes, 12 levels, 256 expanded schema nodes, eight branches per alternative, 16 distinct patterns of up to 256 ASCII characters and a 65,536-byte output check. A further limit of 100,000 validation steps bounds repeated work across array items, alternatives, properties and enum values. Exceeding local limits marks the result unchecked and stops enforced delivery without escalation. Format annotations do not verify URLs. Unsupported enforcement schemas return 400 before inference. A provider-only schema outside the local subset can still be forwarded when enforcement is off. Its local measurement is marked unchecked.

A saved `output_schema` is always enforced. Enable `send_schema` to use it as the generation schema too. A conflicting request schema is rejected. A request's `validation_schema` adds local constraints. Field checks use JSON pointers. `exists`, `equals`, `contains` and `equals_field` operate on the output. `matches_input`, `grounded_in` and `subset_of` compare against the last user message parsed as JSON. A quoted substring proves only that the text appeared in the input. The application still owns factual, editorial and business decisions.

An optional evaluator receives the latest user text, the proposed answer and the configured criteria. Choose a trusted chat provider explicitly. Only a strict boolean verdict can approve an answer. The evaluator has no routing authority. Malformed verdicts, refusals, timeouts and upstream errors stop the request. Each model call uses the caller's permissions and budget.

The router checks one answer by default. With validation enabled, choose up to three validation attempts and the specific failures eligible for escalation. A retry can send the same input to another authorized provider. The router rechecks grants, usage and available estimated spend. Exhausted validation returns HTTP 502 with `output_validation_failed`. Validation and observed budgets buffer streaming output until checks pass.

</details>

<details>
<summary><strong>Playground, media generation and background jobs</strong></summary>

### Playground

Open **Playground** in a workspace or start from a provider account, model or alias. Choose an active API token, then search the catalog and select an authorized target. Playground and alias comparisons only offer targets available to that token. To find a missing model, refresh its provider catalog in **Models** and check the token’s access and selected output format. The browser uses the signed-in session and a token ID. The gateway applies the same grants, limits, metering and traces as it does for client requests.

- Send with Enter or the arrow button. Use Shift+Enter for a new line. Stream text as it arrives when the target allows it. **Stop** interrupts the request. Keep the page open during foreground generation.
- For text prompts, open **Settings → API → Responses**. Choose an available reasoning effort or select **JSON schema** under **Response format** and edit the example. Follow-ups send the visible conversation context to the selected target.
- Enable **Run in background** to queue a non-streaming response. Once queued, you can leave and reopen the chat from **History**. Use **Stop** to cancel. Open the chat before the job result expires so the gateway can save the answer to chat history. Deleting the chat does not cancel a queued job.
- Open **Settings** to adjust generation and routing parameters. **Messages** lets you add system or developer instructions, edit roles or reorder the context for the next turn.
- **Request** previews the outgoing API body. In Chat Completions mode, **Edit JSON** accepts a complete body for the selected target. **Validate** checks compatibility without generating an answer or saving a turn. **Response** shows the sent request, reply, usage, timing and trace link. Copying JSON includes inline file data.
- The cache result appears alongside the turn’s token count while its trace is available. **Repeat turn** resends the displayed step with its original context and settings. Typing the identical text on an unchanged eligible turn also repeats it. For a request like “continue”, choose **Send as follow-up** to include the latest reply. After a different turn, earlier wording alone cannot replay the old step. Reopen that saved turn to repeat it. **Regenerate** and **Retry** bypass response caching.
- **History** lets you reopen, rename and delete conversations. Step back to an earlier turn to try a different prompt or target. Later turns remain accessible. Regenerating and retrying send new requests and can incur charges.

The gateway automatically saves submitted turns in the workspace until you delete the chat or workspace. Titles, messages (including any system instructions you enter), attachments and responses are encrypted in PostgreSQL with `CREDENTIAL_ENCRYPTION_KEY`. Chat history is independent of job expiry and token rotation. Deleting a chat leaves usage records and traces intact. Keep prompts and secrets out of logs and protect database backups.

**Automatic** can return text. To require a file, choose an output format before sending. Available formats depend on the selected target.

| Action | What happens |
| --- | --- |
| Attach files | PDF, Word, Excel, CSV, TSV, text, Markdown and JSON contribute extracted text. Images, WAV, MP3 and MP4 require native input support. |
| Export an answer | Choose a document or table format. Ask for rows or a table for Excel and CSV. |
| Generate media | Select a supported image, audio or video format. The provider must return the requested media. |

#### Generate or edit an image

For an API request, choose a target from `GET /v1/models?purpose=image` and send `model` and `prompt` to `POST /v1/images/generations`. For an existing image, use `POST /v1/images/edits` with multipart uploads or inline data URLs. Direct models and aliases return base64 bytes and the actual output format.

Start in **Playground** or use **Open Playground** on a provider account or alias. Select an API token, choose **Image** under **Output format**, then select a target. The form shows the options available to that token. For a draft on a direct OpenAI connection, choose a listed GPT Image model, **Landscape · 1536 × 864** and **Low**.

- Enter a prompt alone to generate a new image. Add references without a source to guide the new composition.
- To edit a poster, upload it as **Source image** and add the logo and color sample as **Reference images**. Try “Replace the badge in the top right with the logo in reference 1. Match the mint green in reference 2. Keep the rest of the poster unchanged.” Click a thumbnail to enlarge it. Each image can be replaced or removed separately.
- For a targeted edit on a supported model, add a PNG mask with the same dimensions as the PNG source. Make the edit area fully transparent. Models may redraw other areas. **Keep unmasked pixels unchanged** locks the output to a supported source size and restores the source in opaque areas. A hard mask edge can leave a visible seam.

Use still PNG, JPEG or WebP files. The source, references and mask share a six-file, 5 MiB limit. Some models accept fewer images. Send your instruction, then preview and download the result in the conversation. Choose **Edit image** beside the download to use that result as the source for a new instruction. **Reuse prompt** copies text only. Add any references and mask again before submitting a new edit. Each submission or restart can incur charges.

Connection, model and alias settings control image output, source editing, references and masks. On a published alias, choose **Open Playground**, set **Output format** to **Image**, then select the size, quality and any input files.

#### Generate video or audio

New direct OpenAI API key and OpenRouter accounts have video enabled by default. Existing video settings are preserved. For animations, check **Enable OpenAI-hosted video** in the OpenAI account editor. Reopen Playground, choose a listed target such as GPT-6.3 Astra, then select **Video (.mp4)**. Describe one short scene. The model writes and runs animation code in a fresh [OpenAI-hosted container](https://developers.openai.com/api/docs/guides/tools-shell) with outbound networking disabled. Include any facts you want shown in the prompt. The model cannot visit URLs. Check the target’s output limit for reasoning and code. OpenAI bills for model tokens and container use. Ordinary chat keeps using Chat Completions. Codex subscriptions do not expose video generation through this router.

For an approval step, see the [video planning and rendering aliases](examples/video/README.md). Your app can revise the proposed scenes, script and music before submitting a separate render job.

For [OpenRouter video generation](https://openrouter.ai/docs/guides/overview/multimodal/video-generation), check **Enable text-to-video models** in the OpenRouter account editor. Reopen Playground after changes. Video generation can incur separate charges. Tokens with a token usage budget cannot use this adapter because it provides no token counts.

Audio and video require a provider that generates the requested media. For audio, select a supported MP3 or WAV output and enter a voice supported by the model. If a selected target lacks a format, choose another target or clear the selection before choosing the format.

### Background inference

Open **Jobs** at `/o/<org-id>/w/<workspace-id>/jobs` to see work submitted in your signed-in workspace, including submissions from API clients. Search by target, job ID or trace ID and filter by status or API token. Open a job to inspect its trace, timing and errors or cancel pending work. The answer appears automatically when the job succeeds. You can copy the answer or switch to **Full JSON**. **Erase result** permanently removes the saved response for the workspace and the submitting client.

**Continue in Playground** starts a draft from visible messages and the answer. **Reuse prompt** copies only the latest user text. Reattach files as needed. **Edit image** loads the chosen result as a source image. Sending any draft creates a separate saved conversation. Erasing or expiring the job result leaves that chat intact.

Successful non-streaming responses include user and assistant input turns by default. Set `include_input` to `false` to omit them. Never log raw responses.

Choose **Restart job** in the list or on the detail page to run a finished job again. This creates a new job with the same input and target, its own ID and a link to the original. The original result and trace stay unchanged. The router checks current permissions and limits, and another run may incur provider charges. If the original token is unavailable, choose an active token. For older jobs without a saved input, re-enter the prompt or JSON in Playground. Revoking a token cancels outstanding jobs and leaves finished jobs available until their normal expiry.

For bulk inference, use `POST /v1/batches` with up to 100 inline requests or an uploaded JSONL file. Each item runs as a separate job and can use its own model or alias. Standard provider rates apply by default.

Submit a non-streaming Chat Completions body to `POST /v1/jobs` with a stable `Idempotency-Key`. Poll the returned location or subscribe to its `/events` stream, then fetch `/result`. Use `DELETE` to cancel or erase a saved answer. To run the saved request again, send `POST /v1/jobs/{id}/restart` with a new idempotency key and an empty body.

For eligible OpenAI text jobs, add `X-AI-Processing: batch` or choose **OpenAI Batch** when restarting a job. [OpenAI Batch](https://developers.openai.com/api/docs/guides/batch) offers discounted processing with a 24-hour window. Standard processing remains the default for new jobs.

Each router runs bounded async consumers. PostgreSQL [row claims](https://www.postgresql.org/docs/current/sql-select.html) coordinate the queue. Live and queued calls share account ownership, project slots, rate limits, budgets, schema validation, traces and feedback. The existing metadata worker also cleans expired records. No additional service is required.

| Setting in `.env` | Default | Meaning |
| --- | ---: | --- |
| `JOBS_CONCURRENCY` | 2 | Concurrent standard jobs per router process, from 1 to 32 |
| `JOBS_BATCH_CONCURRENCY` | 2 | Concurrent OpenAI Batch jobs per router process, from 1 to 32 |
| `JOBS_MAX_PENDING` | 100 | Maximum waiting, running and cancelling jobs combined per workspace |
| `JOBS_QUEUE_TTL_SECONDS` | 900 | Latest allowed start, measured from submission |
| `JOBS_RESULT_TTL_SECONDS` | 3600 | How long a successful result can be retrieved after completion |

The jobs API temporarily stores encrypted inputs and outputs in PostgreSQL using `CREDENTIAL_ENCRYPTION_KEY`. The encrypted input stays available for manual restart until the job leaves history 24 hours after it finishes, even if its result expires or is erased early. Limit database and backup access and protect the key separately. Keep using live Chat Completions for applications that must avoid storing request or result content in the router database. Retained job metadata has no message text. Token rotation, grant changes and workspace edits can invalidate outstanding jobs. During upgrades, drain important work before stopping the supervisor. An interrupted paid call is never automatically replayed.

</details>

<details>
<summary><strong>Traces, feedback and policy comparisons</strong></summary>

### Traces and application feedback

Admitted calls return `X-AI-Trace-ID`. Send `X-AI-Trace: true` for direct and alias requests to add `routing` to non-streaming JSON. This records the requested alias, workspace revision, task rule match, decision latency, cache state, reported classifier usage, ranking explanation, selected model and attempt outcomes when available. For an alias, compare the top-level `model` and `routing.requested` to the requested name. Check the last successful attempt against your own upstream model allowlist. The standard `usage` field covers the returned answer only. `routing.total_tokens` includes all reported attempts, classifiers and evaluators. Missing usage makes the total unknown. `estimated_usd` is an admission estimate. `usage_estimate_usd` uses observed token counts and known prices. Subscription charges and missing rates remain unknown.

Send a unique printable ASCII `Idempotency-Key` up to 128 characters to prevent duplicate dispatches with the same token for 24 hours. A repeated key reaching admission returns HTTP 409, including while a request is pending. Earlier authorization or capacity checks can still reject it. Keep the same credential across retries. The idempotency record stores a keyed digest and no answer. Separately, [exact response caching](#response-and-prompt-caching) can retain eligible answers in memory for reuse and inspection by the workspace owner. Use a fresh key for an intentional new request. To force a fresh generation, also send `X-AI-Cache: bypass`.

```sh
curl -H "Authorization: Bearer $API_TOKEN" http://localhost:4501/v1/traces
curl -H "Authorization: Bearer $API_TOKEN" "http://localhost:4501/v1/traces/$TRACE_ID"
curl -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d "{\"trace_id\":\"$TRACE_ID\",\"accepted\":false,\"reason\":\"incomplete\",\"score\":0.3}" \
  http://localhost:4501/v1/feedback
```

PostgreSQL stores payload-free summaries of admitted calls for up to 30 days, including streams and requests without inline tracing. The metadata worker performs cleanup even with public sync disabled. Each token can list its latest 50 executions under the current workspace revision, project and token policy. For an older request, use its `X-AI-Trace-ID` with the same token to retrieve one retained summary. Trace history uses PostgreSQL and excludes messages, answers and raw task text. An explicit task has a token-specific fingerprint. Submit a boolean `accepted`, optionally a score from 0 to 1 and a reason from `incorrect_facts`, `format`, `incomplete`, `irrelevant`, `unsupported_claim`, `quality`, `safety` or `other`. Resubmission replaces that rating. The `quality` section groups ratings of delivered answers by alias, task fingerprint and selected model. Ratings inform the opt-in controlled rollout guard. They never promote a model automatically.

**Activity** summarizes requests made to this alias under the current policy across the selected window. Recommendations use the latest 2,000 matching jobs. The report covers approximate latency percentiles, estimated router overhead, attempts, recoveries, usage coverage, cached input and reasoning tokens, web operations, structured checks, and application acceptance. Cost per accepted result includes failed attempts and requires complete price and acceptance coverage. Recent executions also show calls through a parent alias, earlier versions and evaluation runs.

### Compare policies with a replay dataset

Use **Aliases → Evaluate** with an active token and a JSON array of curated cases. Preflight is the default. A live comparison requires confirmation, uses the same metering as an application request and can include a direct provider baseline. The browser accepts up to 50 cases and 100 requests per run. Both targets must satisfy the case's response schema and local `validation_schema`, even when the baseline receives no local validation instructions. An unsupported case schema blocks replay. Direct baselines cannot enforce per-request alias budgets, so use only alias targets for cases that include those limits. For a comparable task, supply explicit effort and search options in the case when needed. Exported results exclude message and response text. Stopping a live run cannot undo charges already incurred.

For the CLI, copy [the example suite](examples/benchmark.json) and replace its targets with accessible IDs. Use curated examples safe to send to every participating provider. The first arm is the baseline. Replay runs candidate arms separately from production traffic and never serves their answers to application users.

```sh
backend/.venv/bin/python scripts/benchmark.py examples/benchmark.json
# Set API_TOKEN in the environment for preflight and replay.
backend/.venv/bin/python scripts/benchmark.py examples/benchmark.json --preflight
# The next command can incur charges.
backend/.venv/bin/python scripts/benchmark.py examples/benchmark.json --run --repeats 3 > report.json
```

The dry run validates the suite without sending requests. Set `--base-url` to an HTTPS router origin or a loopback HTTP origin. Each live trial gets its own idempotency key. Re-running the CLI starts new jobs and can incur charges again. The tool rotates arm order and reports accepted counts, valid-response median, p95 and p99 latency, paired median differences against successful baseline cases, and model counts per case. Set `send_task`, `send_task_id`, `effort` or `bypass_cache` per arm. Evaluation calls use `X-AI-Evaluation: true` to exclude their traces from production alias metrics and rollout decisions. They still count toward request, usage and capacity limits. Cases can check `expected_json`, required text fragments with `contains`, and `require_search`. Total reported tokens per accepted answer include failed attempts, classification and evaluation. Missing usage makes that metric unknown. The report omits messages and answers. Review representative samples for factual quality independently.

### Reasoning compatibility and errors

Omit `reasoning_effort` for the model default. The string `"none"` requests an explicit level. **Models → Workspace models** shows provider-advertised levels. Refresh the catalog after provider changes. For direct models, `GET /v1/models` includes `reasoning_efforts` when advertised. For an alias, inspect the common and variant-specific levels with `OPTIONS`. A missing list means unknown support.

When an upstream HTTP request fails, inspect `error.provider_status` and `error.message`. For recognized rejections, `error.provider_error` can also include a safe `code`, `param` or `reason`. For example, `unsupported_parameter` with `param` set to `temperature` means you should omit that option or select a compatible model. The gateway keeps raw provider messages private and falls back to HTTP status guidance when it cannot identify a cause.

Chat routing filters incompatible connections before inference. An effort rejection returns HTTP 400 with `unsupported_reasoning_effort`. The router never substitutes a different effort. If no level list is published, the adapter may still reject the request. Codex schema and context errors use `unsupported_output_schema` and `context_length_exceeded` (400). Quota and rate limits use `codex_rate_limited` (429). Unclassified failures use `codex_turn_failed` (502). After streaming starts, check the SSE error object. Raw provider diagnostics stay private.

</details>

<details>
<summary><strong>Web search and token permissions</strong></summary>

### Provider web search

In Playground, enable **Web search**. If SearXNG is also available, choose **Provider web search** to use the model provider’s search service. Compatible OpenAI API models use the [Responses web search tool](https://developers.openai.com/api/docs/guides/tools-web-search). The model decides when to search. OpenAI can charge for searches and retrieved content. Completed searches show an OpenAI indicator with any reported queries and cited sources.

API clients request search with `"web_search_options": {}` on chat completions or standard jobs. The alias’s search provider takes priority. For direct models and unpinned aliases, `API_SEARCH_PROVIDER` defaults to `provider`. Set it to `searxng` to route those searches through the configured SearXNG instance. Clients cannot override the configured provider.

### Optional SearXNG search

Provider web search is the default. To offer [SearXNG](https://docs.searxng.org/dev/search_api.html) alongside it, add these settings to `.env` and run `docker compose up -d`.

```dotenv
COMPOSE_PROFILES=searxng
SEARXNG_URL=http://searxng:8080
```

The bundled service has no published host port. For an existing instance, set only `SEARXNG_URL` to its base URL and enable JSON in `search.formats`. Unset the URL and recreate the router to remove the option. Review any aliases pinned to SearXNG before disabling it. They will reject search requests until reconfigured.

In Playground, enable **Web search** and choose **SearXNG**. The latest user message is the search query. Select the SearXNG indicator on a response to see the query, sources and retrieval time. Under **Aliases → Responses**, select a default or restrict an alias to one provider. SearXNG sends the query to its configured search engines. The model receives the conversation plus up to five result snippets and links. These count toward model input and context limits.

### Verifying Codex web searches

For Codex connections, read the top-level integer `web_search_calls` from a successful Chat Completions response. For SSE, read it from the chunk with `choices[0].finish_reason == "stop"`, before the optional usage-only chunk and `[DONE]`. This works with or without `stream_options.include_usage`.

* A positive count means Codex reported completed web search items for this thread and turn. The router counts each item ID once, including older events without an action. It excludes starts, page opens, find-in-page actions, and events from other turns. It exposes no queries or search results in this field.
* When available, non-streaming Codex results include counts by action in `web_operations`. Opening a page (`openPage`) can occur even if `web_search_calls` is zero.
* Zero means no completed search was observed, even if the request enabled web search. A missing field means verification is unavailable, as on other providers. Require a successful response and a positive count when a workflow needs evidence of search. Verify citations separately.
* For structured output, the Codex adapter removes unsupported `format: "uri"` annotations from schema nodes before submitting the turn. It preserves the string fields, required lists, other formats and literal values. Continue validating returned URLs in your application. Other providers receive the original schema.

### Token permissions and limits

Enable **Limit this token to selected aliases** to require the application's requests to pass through saved policies. The token cannot call connections, standalone decision models or native WebSockets directly. The selected aliases still need connection and model access, including for classifiers and evaluators. Deleting a granted alias removes the grant even when someone later reuses its name. The default allows direct and alias requests within existing grants.

New personal tokens default to all current and future connections. Project tokens can only narrow their project’s grants.

* Clear **Include all current and future provider accounts** to freeze the current list. Check only the accounts this application needs. One selected ChatGPT connection pins routing to it. Several grant access to those connections. Configure routing separately in Aliases. Renames update token grants. Disconnecting removes explicit grants, even if the name is reused.
* Clear **Allow all enabled models** to select exact IDs across the permitted connections. Workspace restrictions still apply. Both discovery and chat enforce the selection. A provider header cannot expand access. Native WebSockets require an explicitly trusted project with `codex=true` and no token-level connection, model, rate or usage restrictions.
* Set expiration in your local time. The optional rolling one-minute limit counts admitted chat attempts in addition to the project limit. Request counts and last chat time start when metering is installed. The token list and details update usage every 30 seconds while visible.
* Optional daily and monthly **token-count limits** reset at midnight UTC on the first day of the next period. For USD limits, use Budgets. The router admits one chat at a time for budgeted tokens. Each request counts toward its start period. A response may cross the threshold. Subsequent chats return HTTP 429. This is a usage threshold, not a hard billing cap.
* For budgeted streams the router requests usage from the upstream. Missing usage on a successful response or a restart during an unsettled request blocks further budgeted chats for the period. Unreported totals are excluded from displayed counts. No prompts or responses are stored for metering.

* Tokens authenticate API requests independently of browser sessions. Signing out removes the selected browser sign-in. Revoke a token in the dashboard to stop subsequent API requests. Bearer tokens cannot manage settings.

```sh
curl -H "Authorization: Bearer $API_TOKEN" http://localhost:4501/v1/models
```

Use `http://localhost:4501/v1` as the OpenAI client base URL. Set the client's API key to the new token. Send the exact model ID returned by discovery to `POST /v1/chat/completions`. The endpoint supports JSON and SSE. Raw Codex RPC uses `ws://localhost:4501/` for explicitly authorized clients only.

Use the `id` returned by discovery as the OpenAI SDK's `model` argument. For a provider account the format is `<account>/<model>`. For an alias use the name as shown under **Aliases**.

```sh
curl -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  http://localhost:4501/v1/chat/completions \
  -d '{"model":"personal/gpt-6.3-astra","messages":[{"role":"user","content":"Hello"}]}'
```

Use the same IDs for jobs and Playground. `X-AI-Provider` filters model discovery to one account. A provider selector cannot override an alias. Model grants and upstream requests use the exact provider model ID.

</details>

<details>
<summary><strong>Monitoring, costs and budgets</strong></summary>

### Monitoring

See the [operator runbook](deploy/monitoring/RUNBOOK.md) for alert investigations.

Open **Activity** at `/o/<org-id>/activity` to compare usage across your workspaces. In **Logs** at `/o/<org-id>/logs`, search for the response's `X-AI-Trace-ID` to inspect the decision, calls, validation, retries and delivery. Open a workspace for its own **Overview** and **Logs**. The newest requests update every five seconds. The charts update every ten seconds for the last hour or day and every thirty seconds for longer periods. Updates pause in hidden tabs and resume when you return.

### Costs and budgets

Open **Account → Activity → Costs** to compare API spend across workspaces, providers, models and tokens. Within a workspace, **Overview → Costs** shows its own calls and lets you reconcile them against provider statements. Known spend includes estimates. The report separates provider charges, estimates, incomplete results, local usage and subscription calls.

Use **Budgets** in either sidebar to add a USD limit that resets every specified number of hours, days or calendar months. A workspace limit covers every metered request in it, including API calls, jobs, Playground and evaluations. **Track only** leaves traffic unchanged. **Enforce** reserves funds before each paid call and blocks requests whose maximum price is unknown. Enforced budgets can also use provider input counts with an adjustable safety margin. All matching limits apply together.

### Console logs

The router writes one request summary to the console at `LOG_LEVEL=INFO` and a short line when it dispatches a model call. Use the request ID to follow classifier, answer and evaluator calls. The summary includes HTTP status, elapsed time, trace ID and reported token total when available. Unknown usage is labeled explicitly. The application log uses endpoint templates and excludes query strings, request bodies, provider responses, cookies, API keys and OAuth codes. The router generates an `X-Request-ID` even for rejections before admission. Restrict access to logs and trace identifiers.

```sh
docker compose logs -f router worker
```

Set `LOG_FORMAT=json` for structured events. Set `LOG_LEVEL=WARNING` or `ERROR` in `.env` to reduce output and recreate the services. Codex's own diagnostic files and Docker's log retention settings are separate.

</details>

<details>
<summary><strong>Model registry, pricing and TypeSafe decisions</strong></summary>

## Model registry and workspace measurements

Open **Providers** or **Models** in the account view to browse the installation's [reviewed YAML catalog](catalog/README.md). No upstream sign-in or API key is needed to browse. Every model has at least one provider listing. Listings keep their exact upstream IDs, API or subscription channel, supported inputs and outputs, limits, prices, documentation and review dates. A listing marked **Reference only** describes a provider operation the router cannot currently serve.

**Account → Models → Self-hosted** shows the last successful inventories from your Ollama, LM Studio and vLLM accounts. Each row identifies its workspace and provider account, even when several servers list the same model ID. Select the model to open its workspace details. To refresh an inventory, open **Models → Workspace models** in that workspace and select **Refresh**.

In a workspace, **Models → Catalog** uses the same records. **Enabled here** checks the last saved inventory and current direct connection rules. For combined filters, one listing and one enabled account must meet the conditions. A listing alone never makes a model appear in `/v1/models`. Token permissions, alias rules, available quota and live discovery still apply at request time. A model's media tools are shown separately from its native outputs.

Open **Models → Workspace models** to manage discovered IDs, including custom endpoints and unreviewed models. Select a model for capabilities, source timestamps, external benchmarks when published, endpoint comparisons, account quota and local traffic. An em dash means unknown. **Edit → Metadata overrides** sets connection-specific limits and base prices. Clear these fields to restore automatic values. Overrides cannot grant access.

The signed-in account reads public specifications from `GET /api/account/catalog` and its private self-hosted listings from `GET /api/account/catalog/local`. The workspace reads `GET /api/workspace/catalog` with its own `X-Workspace-ID` for its local listings, direct account availability and seven days of measurements from completed hours. Only verified public listings contribute to installation-wide model measurements. See the [operator guide](catalog/README.md) for aggregate counters and rollback commands.

Use **Model activity** in workspace **Overview** or account **Activity** to search all models used in the selected period, including models grouped under **Other models** in the chart. Select a model ID to see matching logs. History stays visible after a model leaves the inventory. Calls and reported usage count toward the model that served each attempt. A request counts once against its last dispatched answer model. The table shows reporting coverage for incomplete usage and marks calls without a price as **Unpriced**.

Exact provider, channel and model keys join public facts to trusted endpoints. Google resource prefixes are stripped for lookups only. Private destinations never inherit hosted pricing. Subscription connections use quota. Workspace overrides and fresh provider facts take precedence over reviewed rates. The router requires a matching price rule to estimate variable charges.

The Compose `worker` and Kubernetes `metadata-worker` use the router image. The migration process seeds a fresh installation and the worker checks for reviewed YAML changes. A PostgreSQL advisory lock prevents overlapping worker passes.

| Setting | Default | Purpose |
| --- | --- | --- |
| `CATALOG_REFRESH_SECONDS` | `300` | Check the local YAML for a new revision. Range 60–86,400 seconds. |
| `METADATA_PUBLIC_SYNC` | `true` | Enable optional external lookups. Turning this off hides previously cached external data. Local YAML and workspace measurements continue to work. |
| `GROK_CLIENT_VERSION` | Empty | Optional `MAJOR.MINOR.PATCH` pin for the Grok OAuth protocol. Leave empty for automatic refresh. |
| `METADATA_CATALOG_SECONDS` | `900` | Refresh OpenRouter data, including reported benchmarks, and private account inventories. |
| `METADATA_PRICE_SECONDS` | `21600` | Refresh each shared price source independently. Range 900–86,400 seconds. |
| `METADATA_ENDPOINT_SECONDS` | `300` | Target refresh age for OpenRouter endpoint pricing, uptime, latency and throughput. |

Every six hours the worker downloads public price tables from the fixed URLs in [the feed registry](backend/price_feeds/__init__.py). It stores normalized USD rates and the last successful refresh time for each source in PostgreSQL. No model lists, workspace data or credentials are sent to pricing sources. Inference reads local snapshots. A failed or empty download leaves that source's previous snapshot and timestamp intact.

For missing or expired reviewed pricing, the router selects the first fresh table matching the provider and exact model ID. It checks [Pydantic genai-prices v3](https://github.com/pydantic/genai-prices/blob/main/prices/README.md#download-data), [LiteLLM](https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json), [models.dev](https://models.dev/), [Portkey](https://github.com/Portkey-AI/models#api) and [llm-prices](https://www.llm-prices.com/) in that order. A reviewed listing marked variable requires a matching context, date or time schedule.

The optional worker feed downloads [OpenRouter model data](https://openrouter.ai/docs/api/api-reference/models/get-models) and checks [endpoint statistics](https://openrouter.ai/docs/api/api-reference/endpoints/list-endpoints) only for connected models matching public OpenRouter IDs. These lookups can reveal interest in those public IDs to OpenRouter. They send no prompts, account names, keys or custom URLs. The worker processes up to 100 model IDs per pass, checks for due work approximately every minute and retries failed refreshes on later passes. Expired data stays marked stale. Stale prices are excluded from cost estimates.

An exact response with an empty endpoint list is cached for the configured interval. If a provider returns a different model ID, the worker ignores those measurements, preserves the previous timestamp and waits one endpoint interval before retrying. Restarting the worker clears this retry delay.

When a workspace has an xAI OAuth connection, the worker also checks the [stable Grok CLI release](https://x.ai/cli/stable) every six hours. This public request contains no connection details. A failed refresh keeps the last valid version. Without a saved version or with `METADATA_PUBLIC_SYNC=false`, the router uses the bundled version. An explicit `GROK_CLIENT_VERSION` overrides both and disables the release check. The router sends `X-Grok-Client-Version` only to the Grok OAuth proxy.

The router refreshes private inventories and subscription limits in the process that already holds the account credentials. Subscription limits are checked approximately every five minutes. The **Workspace models** tab also refreshes when opened, when you press **Refresh** and every five minutes while visible. Live inference continues to check access separately from saved snapshots.

Local HTTP inference metrics are stored per workspace, connection, model and minute for 30 days. They include failures, rate limits, timeouts and end-to-end duration. First-token time requires observed deltas. Output throughput includes request overhead. Estimated spend reprices complete usage at current base rates and excludes cache discounts, tiering and extra fees. It is not an invoice. Structured output validity covers JSON objects and the bounded schema subset described above, including collected streaming responses. The app reports checked, invalid and unchecked counts separately. The counters store no prompts or replies. Raw Codex WebSocket traffic is excluded.

## TypeSafe decisions

In **Provider accounts → TypeSafe → Add API key**, save your TypeSafe API key. **Models → Workspace models** shows the Jev aliases and pinned versions from [your account catalog](https://docs.typesafe.ai/api/list-models). Use a router API token for the following requests.

```sh
curl -H "Authorization: Bearer $API_TOKEN" 'http://localhost:4501/v1/models?purpose=decision'

# Example for a connection named decisions. Use an ID returned by discovery.
curl -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  http://localhost:4501/v1/systemone \
  -d '{"model":"decisions/jev-latest","state":"I was charged twice","questions":{"billing":{"type":"noul","instructions":"Is this about billing?"}}}'
```

The router accepts [System One](https://docs.typesafe.ai/api/system-one) questions of type `noul`, `choice`, and `score`. The response contains the provider-reported model, answers, and usage. Both input and output tokens count toward the router token budget. Connection and model permissions apply. Chat discovery and Chat Completions exclude these models. Every decision requires an explicit model selection.

</details>

<details>
<summary><strong>Networking, account policies and Codex workers</strong></summary>

## Networking and secrets

Loopback is the default. For LAN access, set `LAN_IP` and `OIDC_ADDITIONAL_ORIGINS=["http://192.168.1.101:4501"]` in `.env` using your actual LAN address. Create a local `compose.override.yaml` beside `compose.yaml`. Git ignores it and Docker Compose loads it automatically when you omit `COMPOSE_FILE` and `-f`.

```yaml
services:
  router:
    ports:
      - "${LAN_IP:?Set LAN_IP in .env}:4501:4501"
```

PostgreSQL stays on an internal network. HTTP exposes credentials, cookies and prompts to network observers. For untrusted networks terminate TLS at an HTTPS reverse proxy and configure the corresponding public origin. Some issuers reject LAN HTTP callbacks.

Do not commit `.env` or share rendered Compose output. Docker administrators can inspect container environment variables. Back up the database, encryption key and account volume separately. To migrate existing installations reuse the original database password and master key. Keep the database role and database name consistent with the existing installation. The local PostgreSQL startup script creates missing objects without changing existing role passwords.

## Routing and account policy

The router uses PostgreSQL through SQLAlchemy’s async engine, SQLModel AsyncSession and psycopg 3 for all application data, including reset attempts. There is no runtime SQLite fallback. Codex manages its own worker files and diagnostic logs separately.

The migration service creates the PostgreSQL schema and installs the database functions and triggers before the router and worker start. Sign-ins are independent of organization memberships. A person without a membership can create an organization or accept an invitation. Each workspace records its first successful answer independently of cost history retention.

Provider configuration is stored in PostgreSQL. Accounts, projects, routing policies and credentials belong to registered workspaces. The API never seeds them from the deployment environment. Multiple accounts can use the same provider. Local provider accounts can each use a different base URL.

### Connect ChatGPT on a local installation

In **Provider accounts → OpenAI → Add with OAuth**, enter a unique account name and select **Continue with ChatGPT**. Leave the page open, choose **Open OpenAI** and enter the one-time code there. Use a trusted browser on localhost or HTTPS. Never share the device code. If your organization restricts device sign-in, check with the ChatGPT workspace administrator.

The router waits up to 15 minutes for approval. After confirmation it checks the account type, adds the worker to your workspace and opens **Models → Workspace models**. No API key or restart is required. Repeat with a different name for each subscription. Select a connection by name or create an alias in **Aliases**. Personal API tokens include these connections.

**Reconnect** keeps the current login until a new one succeeds. **Disconnect** stops that worker and removes its saved login from the account volume. Remove dependent project pins first. Device codes are bound to the current browser session. Keep the account volume private and use one router replica.

OpenAI limits [Codex app-server authentication](https://developers.openai.com/codex/app-server/) to local or open-source usage. For hosted or commercial deployments, review [Sign in with ChatGPT](https://developers.openai.com/siwc) before enabling subscription access.

### Optional operator-managed Codex accounts

Copy the workspace ID from **Workspaces → Edit** and set the shell variable `WORKSPACE` to that ID. Each workspace has its own workers, account homes and reset ledger. Stop the router before changing worker configuration. These commands write to the selected workspace in PostgreSQL.

```sh
docker compose stop router
docker compose run --rm --entrypoint router-admin router --workspace "$WORKSPACE" set-account primary
docker compose run --rm router device-login "$WORKSPACE" primary
docker compose run --rm --entrypoint router-admin router --workspace "$WORKSPACE" set-project app --provider codex --pin primary
docker compose up --build --watch
```

* Repeat `set-account` and `device-login` for each subscription. All eligible accounts are shared across the workspace by default. Create a round-robin alias to distribute requests. A pin never falls back.
* Direct requests naming one Codex subscription skip pool ranking and the quota lookup when automatic resets are off and the account has no known exhaustion. Codex can still return HTTP 429. Model visibility, permissions and gateway budgets still apply. Alias routing, API-key identity checks and earned resets retain their account checks.
* For API billing, use `set-account NAME --key-stdin` with `docker compose run --rm -T` and pipe the key from a secret manager. The key is encrypted in PostgreSQL and bound to the workspace and account. API mode can incur charges immediately.
* Use `remove-account NAME` to remove the database configuration after clearing affected project grants. The persistent subscription home remains on the account volume. Use `auto-reset on` or `auto-reset off` to change the workspace reset policy. New workspaces start with automatic resets off.
* Earned reset attempts require fresh exhaustion across every eligible subscription, all natural resets more than one hour away and at least two credits on the selected account. Unknown quota or an eligible API account blocks spending. The PostgreSQL reservation rechecks the nearest reset, workspace revision and token grants after quota refresh. The ledger reserves at most one attempt per subscription per rolling 24 hours, including failures and timeouts. Use one replica.
* `docker compose exec router router-models --workspace "$WORKSPACE" --check` inspects local catalogs without starting inference. Visible models are enabled by default. Disabled IDs are scoped to owner and provider. HTTP discovery uses `GET /models`, and Codex uses `model/list`. Set **Model catalog refresh interval (minutes)** under **Account → Workspaces → Edit**. Successful provider listings default to 60 minutes per workspace, configurable from 1 to 1,440 minutes. This setting is independent of local YAML publication, metadata sync and response caching.
* For 30 seconds after expiry, a direct request for a known model can reuse the prior listing while one background refresh runs. Workspace restrictions and token permissions still apply. Removed or hidden models stop matching once the new listing arrives. Cold lookups, expired listings outside this window and expired catalogs for alias ranking wait for discovery. A direct lookup for an unfamiliar model can recheck a fresh listing at most once per minute per catalog. Failed cold or expired lookups return HTTP 503 and retry after five seconds.
* HTTP providers support text chat and JSON Schema. Sampling controls vary by model. Only direct Claude chat accepts client function calls and tool messages. Hosted web search remains independently configurable. Codex chat uses ephemeral environment-free threads and rejects explicit output token limits.
* Project limits default to 60 requests per minute, four concurrent requests and 4096 output tokens for HTTP providers. Chat and job requests allow 1 MiB of text and 5 MiB of raw attachments within an 8 MiB JSON body. Ordinary upstream responses are capped at 8 MiB. The dedicated video adapter accepts an MP4 download up to 12 MiB. Native RPC bypasses HTTP limits. Restrict this grant to trusted clients. Provider credentials entered in the panel are encrypted in PostgreSQL. A saved API key cannot be transferred to a different destination.

</details>

<details>
<summary><strong>Repository layout, deployment and tests</strong></summary>

## Repository layout

* `backend/` keeps router, metadata worker and operator entrypoints at its root. Domain modules live in `api/`, `inference/`, `identity/`, `storage/`, `media/`, `jobs/`, `observability/`, `catalog_sync/`, `costs/`, `providers/` and `protocols/`. Alembic migrations are in `backend/migrations/`, and backend tests are in `backend/tests/`.
* `frontend/` contains Next.js App Router, TypeScript, TanStack Table and React Query hooks generated by Orval from `frontend/openapi.json`. Update FastAPI response models and regenerate the client when editing the API.
* The Docker build exports separate Next.js documents. FastAPI serves organization pages under `/o/<org-id>/` and workspace pages under `/o/<org-id>/w/<workspace-id>/`. It verifies the session and ownership independently for each protected page and API request. Pages and APIs share port 4501. Use Compose Watch for integrated development.

## Documentation server

Set `DOCS_GATEWAY_URL` in the root `.env` to the public gateway origin, including its port if needed.
For local Compose, use `DOCS_GATEWAY_URL=http://localhost:4501`. Run `docker compose up --build docs`
and open [the docs](http://localhost:3000/ai-gateway/). Readers can override the server in the top bar.
The selection stays in their browser.

**Try it** sends live requests directly from the browser to the selected gateway. The tab remembers
the API token for each gateway origin across page changes and reloads using `sessionStorage`.
Choose **Clear token** in the dialog to forget the selected server’s token before closing the tab.

For cross-origin requests, set `DOCS_ORIGIN` on the router to the exact
origin serving the docs, including the port and excluding the path. Restart the router after changing
it. This allows bearer-token requests under `/v1/` without cookies. Local Compose defaults to
`http://localhost:3000`. Set `DOCS_ORIGIN=` to disable it. Outside Compose, access is off by default.

For a static site, export `DOCS_GATEWAY_URL` before running `npm --prefix docs run build` and
`npm --prefix docs test`. Rebuild after changing the default. The URL is public and must contain no credentials.

For LAN access, publish the router on your LAN address as described in Networking and secrets.
Set `DOCS_GATEWAY_URL=http://192.168.1.101:4501` and
`DOCS_ADDITIONAL_ORIGINS=["http://192.168.1.101:3000"]` in `.env`, substituting your address.
This keeps localhost available and allows the specified LAN origin. Recreate the docs and router
services after changing these settings. Use HTTPS on untrusted networks.

Set `DOCS_URL` to the public docs origin before building if it differs from `https://docs.wardnai.dev`.
The build uses this origin for canonical URLs, the sitemap and discovery links. Serve `docs/build/` at
`/ai-gateway/`. Each guide and API operation has an `index.md` alongside its HTML, with a Markdown
alternate link in the page head. The Markdown uses the configured gateway URL, independent of a
reader’s browser settings.

To preview the production build, run `npm --prefix docs run serve -- --port 3000`. Open
[the index](http://localhost:3000/llms.txt) to choose a page or
[the full text](http://localhost:3000/llms-full.txt) to read all pages together. These files are
generated during the production build. Restart the preview after rebuilding. The Compose development server uses hot reload instead.

For static hosting, map the following paths on the docs origin. On a shared domain, merge the
sitemap and resource entries into the existing root files to preserve other sites’ discovery rules.

| Public path | File in `docs/build/` |
| --- | --- |
| `/robots.txt` | `robots.txt` |
| `/llms.txt` | `llms.txt` |
| `/llms-full.txt` | `llms-full.txt` |
| `/.well-known/ai-catalog.json` | `ai-catalog.json` |

Enable compression for text assets and serve `.md` files as `text/markdown`. Cache fingerprinted
assets under `/ai-gateway/assets/` separately from HTML and discovery files.

The API Reference uses [the inference OpenAPI document](docs/static/inference.openapi.json).
It covers workspace API token requests to the gateway’s HTTP endpoints under `/v1`.
The browser client uses a separate contract in `frontend/openapi.json`.

After changing inference routes, update the examples and tags in `docs/scripts/export_inference.py`.
Regenerate the document from the registered routes and restart the docs server or rebuild the site.

```sh
(cd backend && PYTHONPATH=. uv run --locked python ../docs/scripts/export_inference.py)
```

Add `--check` to verify the committed schema. Generated pages in `docs/content/operations/` are ignored by Git.

## Deployment and tests

CI runs strict mypy for Python 3.14 and 3.12 on Python modules under `backend/`, including new modules. Alembic files under `backend/migrations/` are excluded.

Run both checks from the repository root with the following command.

```sh
(cd backend && uv run --locked --no-build mypy && uv run --locked --no-build mypy --python-version 3.12)
```

Keep one router supervisor for Codex worker homes. PostgreSQL leases coordinate project, alias and HTTP provider capacity across concurrent requests and router processes. This does not distribute ownership of Codex homes. A crashed process leaves a bounded lease until the request deadline plus one minute. Unsettled budgeted requests remain blocked for the budget period when usage is unknown.

Render the Kubernetes base with `kubectl kustomize deploy`. Supply the same environment values via the `ai-gateway-env` Secret, with PGHOST pointing to the external PostgreSQL service. The migration init container waits for PostgreSQL. The router listens on port 4501. Internal port 4502 serves `/livez` for process liveness and `/readyz` for database schema and worker readiness. Pin the same image digest for the migration, router and metadata worker containers.

Run `bash scripts/check-python.sh --fix` to apply safe Ruff fixes, sort imports with isort and format Python with Black. The script then runs the same checks as CI, including Flake8 and Ruff. Omit `--fix` to check without editing files.

To run these checks before each Python commit, install the optional hook with `uv run --project backend --locked pre-commit install`. Strict mypy runs separately on the backend Python modules. Migrations are excluded.

```sh
uv sync --project backend --locked --python 3.14
npm --prefix frontend ci
PYTHONPATH=backend uv run --project backend --locked python backend/export_openapi.py
npm --prefix frontend run generate
npm --prefix frontend run build
npm --prefix frontend run typecheck
npm --prefix frontend run test:workspace
bash scripts/test-postgres.sh
bash scripts/test-postgres.sh --browser
bash scripts/check-python.sh
npm --prefix backend test
version=$(node -p "require('./backend/package.json').version")
docker build --build-arg APP_VERSION="$version" -t ai-gateway:check .
arch=$(docker image inspect ai-gateway:check --format '{{.Architecture}}')
bash scripts/ci/smoke-codex.sh ai-gateway:check "$arch" "$version"
```

The browser check runs the static build with synthetic data in headless Chrome. The database test script starts and removes an isolated PostgreSQL 19 container. To run pytest directly, set `PGHOST`, `PGPORT`, `PGUSER`, `PGDATABASE` and `DB_PASSWORD` for a test role with schema creation privileges. Each database test runs in its own temporary schema. CI provides PostgreSQL 19. Docker fixtures use synthetic credentials, an offline model and a disposable database. Keep the Codex CLI pin and npm lock in sync when upgrading.


### Provider OAuth setup

The router stores encrypted provider grants in PostgreSQL, scoped to the workspace and connection. Completed connections survive restarts. A pending login is session-bound and must be restarted if the process restarts. Disconnect removes the stored credentials and model rules. Revoke the grant on the provider’s security page to remove consent there too. The router never retries a failed OAuth request with a paid API key.

* **xAI** — Choose **xAI (Grok) → OAuth** and approve the code on xAI’s site. This uses the [shared Grok Build public client](https://docs.openclaw.ai/providers/xai) and requires an eligible account. Discovery and chat use `https://cli-chat-proxy.grok.com/v1` and support models advertised with the chat, language or Responses backend. For Responses models, the router translates Chat Completions requests, streaming events and usage. Stop sequences, seed and frequency or presence penalties are unsupported on this adapter. API keys use `https://api.x.ai/v1`. If the proxy returns HTTP 426, check the stable version and the metadata worker logs. Remove an outdated `GROK_CLIENT_VERSION` pin or set an updated version in `.env` and recreate the router and worker. A failed request is never replayed to test the change.
* **Gemini** — Configure the Google consent screen and a [Web application OAuth client](https://developers.google.com/identity/protocols/oauth2/web-server) with the exact redirect URI `http://localhost:4501/auth/providers/gemini/callback` or the equivalent on your public HTTPS origin. Register each origin used for Google authorization. Set `GEMINI_OAUTH_CLIENT_ID` and `GEMINI_OAUTH_CLIENT_SECRET` in the root `.env` and recreate the router. Restart Compose Watch to load updated settings. If either value is empty, Gemini offers API keys only.
* Under **Google Gemini → OAuth**, enter a Cloud project ID with the [Generative Language API enabled](https://ai.google.dev/gemini-api/docs/oauth) and permission to consume quota. This uses the Gemini developer API with the project sent in `X-Goog-User-Project`. Charges may apply. Google grants the broad `cloud-platform` scope. The router uses S256 PKCE and offline access and sends bearer tokens only to the configured Gemini API. No host ADC, Vertex AI or Gemini consumer subscription is used.

</details>
