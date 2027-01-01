# AI Gateway model registry

This directory is the installation's reviewed source for public provider and model specifications. It works offline. Write concise descriptions in your own words, verify facts with the service offering the model and cite its documentation. Keep private endpoints, API keys, OAuth credentials, prompts and workspace names out of these files.

## What the entries mean

| Record | Identity | Examples of data it owns |
| --- | --- | --- |
| Provider | ID of a built-in adapter | Description, service type, homepage, documentation, status page |
| Model | Stable `creator/model` ID | Name, release, family and what the model does |
| Listing | Provider, channel and exact upstream ID | Protocols, supported inputs and outputs, limits, rates, source and review date |
| Workspace connection | Private ID created on connection | Account access, rules, quota and last successful inventory |

A model can have several listings. A subscription and an API billed by usage remain separate even if they use the same model ID. The router never matches on a display name or an approximate model ID. It removes Google's `models/` resource prefix for lookup only. Renaming a connection keeps its private identity. Deleting and recreating it allocates a new one.

The reviewed catalog is independent of provider credentials. Each workspace adds its own observations and direct account availability. Its owner can also browse self-hosted inventories across their workspaces in the account's Models and Providers views. These private listings stay out of the shared catalog, its cache and installation-wide measurements. A local model ID matching a public listing never inherits the public listing's rates or capabilities.

An exact match on a trusted provider can rule out a known incompatible operation. A model missing from the reviewed list can still be used when its connected account and adapter support it. A new public entry never grants access, creates a credential, changes an endpoint or installs an adapter.

## Add a built-in adapter

Create a module named after the provider ID in [the providers package](../backend/providers/). Subclass [Definition](../backend/providers/base.py) and register one instance in [BUILTINS](../backend/providers/registry.py). The inherited `list_models()` method uses the connection’s authenticated client, follows bounded pagination and returns the visible model IDs. The base class also handles chat filtering, operation support, capability discovery and model facts. Override only the behavior the provider needs. For example, [Mistral](../backend/providers/mistral.py) adds a chat filter and [Gemini](../backend/providers/gemini.py) adds access errors and token limits.

## Add model behavior

Add an ordinary model to the reviewed catalog using the steps below. The gateway creates a [Model](../backend/models/base.py) for each upstream ID in its provider and channel. Pricing, descriptions and limits stay in the catalog and runtime feeds.

When a family needs different request handling, put its subclass in [the models package](../backend/models/) and register it on its provider. Use `model_type` for the default class, `model_families` for ordered matches and `subscription_model` for a separate subscription channel. For example, [Astra](../backend/models/astra.py) inherits GPT behavior and adds hosted media defaults. Keep origin checks on the provider and test the same ID on a custom endpoint.

## Edit the catalog

1. Check `providers.yaml` and the provider’s module in [the providers package](../backend/providers/). The adapter owns the name, upstream URL and implemented methods. All built-in adapters need a profile, including self-hosted services that have no universal inventory.
2. Edit or add a file under `models/`. Each file covers one provider. Quote review dates and aspect ratios. Use a new canonical ID when a release changes identity. A second service hosting the same release should reference it with `extends`.
3. Check the facts against the provider's own service documentation. Do not infer prices from similarly named models, use zero for missing values, or assign a new review date to unverified rows.
4. Run the offline check, review the diff and publish. A worker with the directory mounted checks for changed files automatically. Prepare changes outside the mounted directory when updating several interdependent files. Pin the active revision before copying them if needed.

For example, this is an illustrative manifest for a fictional model. It shows two distinct channels and does not enable either path.

```yaml
schema: 1
provider: openai
reviewed: "2026-01-15"
source: https://example.org/model-reference
defaults:
  operation: chat
  inputs: [text]
  outputs: [text]
models:
  - model: example/sample-1
    upstream_id: sample-1
    name: Sample 1
    description: Write text from short instructions.
    protocols: [chat-completions]
    context: 32000
    output_limit: 2000
    prices:
      - {direction: input, usd: 1}
      - {direction: output, usd: 3}
  - extends: example/sample-1
    upstream_id: sample-1
    channel: subscription
    protocols: [codex]
```

`model` defines one base listing. `extends` references that model directly, regardless of file order. Only name, family, description, release, knowledge cutoff, open weights, operation, input and output formats and embedding dimensions can carry over. `omit` can remove inherited fields. Apply provider defaults next, then the listing's own fields. Lists replace the previous list in full. Set the exact `upstream_id` if it differs from the part after the first slash in the canonical ID. The default channel is `api`.

### Capabilities and prices

Use the [strict schema](../backend/model_registry/schema.py) for the full list of fields. The declared operation distinguishes chat, speech synthesis, audio chat, transcription, realtime interaction, image or video generation, embeddings, decisions, reranking, document extraction and moderation. Record both input and output formats. An audio input alone does not establish speech synthesis. The router derives additional supported media paths from its own adapters. Hosted rendering needs explicit permission on the connection.

Omit facts you cannot verify. An explicit false records unsupported behavior. Specify `dimensions` for embedding vector width, `context` for the token window and `input_limit` and `output_limit` for separate limits. Capabilities can cover reasoning efforts, structured output, batch support, image editing, masks and reference images. Dates use ISO precision appropriate to the source.

When a provider publishes a shutdown date, add `retirement` with the quoted `shutdown` date, the notice URL in `source`, and any suggested upstream IDs in `replacements`. This notice applies to one listing. It never switches models automatically or transfers a deadline to a different provider or subscription.

Prices are USD per million tokens by default. Characters are per million, searches per thousand, and other units per individual minute, hour, second, page, request, megapixel or image. Distinguish text, image, audio, video, and web search. Use `starts` (inclusive UTC date) and `ends` (exclusive UTC date) for effective dates. Optional `min_context` and `max_context` are inclusive input-token counts. `tier`, `resolution` and `quality` require exact matches. Quote dates in YAML. Keep equally specific rates for the same medium and direction disjoint. When a formula cannot be represented, use `variable: true` and explain it in `notes`. The catalog’s base text price omits conditional rates.

[Cost accounting](https://docs.wardnai.dev/api-gateway/budgets-and-costs/call-costs-and-pricing-details/) evaluates applicable rates at dispatch and preserves the evidence for each call. It excludes registry rates older than 30 days. A published rate alone cannot establish the quantity consumed, especially for media, search or hosted containers.

## Sync public model data

[AI Model Catalog](https://models.wardnai.dev/) is the gateway’s only online source for public rates. It also supplies capabilities, supported parameters and retirement notices. Correct public prices and add upstream sources in the catalog service. Edit the local YAML files to change a reviewed offering, protocol or adapter feature.

Set the same values on the router and metadata worker. The hosted API allows free personal use. [Commercial use of the hosted catalog requires an agreement](https://docs.wardnai.dev/models/legal/terms/#commercial-access).

| Setting | Default | Purpose |
| --- | --- | --- |
| `MODEL_CATALOG_URL` | `https://models-api.wardnai.dev` | HTTPS catalog API origin without a path or credentials. Leave it empty to disable catalog downloads and ignore saved public rates. |
| `METADATA_CATALOG_SECONDS` | `900` | Interval between regular index checks, in seconds. |
| `METADATA_PRICE_SECONDS` | `21600` | Maximum age of the upstream checks that support a public rate, in seconds. |
| `METADATA_PUBLIC_SYNC` | `true` | Set to `false` to disable public sync, including the optional Grok CLI version check. |

The [worker](../backend/metadata_worker.py) refreshes one shared PostgreSQL snapshot outside the inference path. It sends no account credentials, workspace names or private model IDs to the catalog.

1. The [catalog client](../backend/catalog_sync/catalog_client.py) requests `/v1/index.json` with the saved ETag. Between regular polls it checks [compact changes](https://docs.wardnai.dev/models/api-reference/models/list-changes/) every five minutes. A change for a supported provider, a truncated page or an upcoming price deadline can prompt an earlier index check. The regular poll catches changes to source freshness even when no model event appears.
2. For each changed hosted provider, the client downloads `/v1/shards/{provider}.json`. It checks the decompressed byte count, SHA-256 digest, schema version, model count and exact listing identities before publishing the snapshot. A failed download leaves the previous snapshot in place. On HTTP 429, the worker waits for `Retry-After` before contacting the catalog again.
3. The router matches the provider, API access, upstream ID and operation. A `304` advances the poll time only. The router checks source age, `valid_until`, review expiry and retirement before using a rate. It never reads a cached third-party price feed.

Account discovery and [workspace performance](https://docs.wardnai.dev/api-gateway/models/model-details/#read-workspace-performance) remain independent. Provider-reported charges, private rates and reviewed gateway prices still apply. See [pricing details](https://docs.wardnai.dev/api-gateway/budgets-and-costs/call-costs-and-pricing-details/) for missing charges and [the runbook](../deploy/monitoring/RUNBOOK.md#public-catalogs) for refresh failures.

## Validate, publish and recover

From the repository root, validate without PostgreSQL or network access after installing the locked backend dependencies.

```sh
PYTHONPATH=backend uv run --project backend --locked python -m model_registry check
```

In Compose the migration and worker containers mount this directory read-only. The release image also includes these manifests for deployments without the mount. In Kubernetes publish updated files in the next image or mount a trusted directory on both jobs. `CATALOG_DIRECTORY` defaults to the bundled directory in the image. `CATALOG_REFRESH_SECONDS` defaults to 300. `METADATA_PUBLIC_SYNC=false` disables optional online reference lookups independently.

```sh
registry() {
  docker compose exec -T -w /opt/codex worker /opt/codex/.venv/bin/python -m model_registry "$@"
}
registry check
registry history
registry diff
registry refresh
registry stats --group-by provider --days 7
registry stats --group-by model --days 7
registry stats --group-by offering --days 7
```

`registry diff` compares the files with the active revision without publishing. It lists added and removed IDs, changed fields and whether the removal guard applies. Use `registry diff --directory /path/to/staging` with a directory readable by the command to review unpublished files. The worker automatically reads the mounted directory, so stage elsewhere or pin before editing it.

Migration 023 seeds an empty installation from valid files. A broken first install fails before the API starts. Later checks atomically publish one validated revision in PostgreSQL or keep serving the last successful one. Identical content does not create another revision. Duplicate YAML keys, aliases, invalid references, invalid prices and conflicting identities fail validation. Removing or reassigning more than 20% of existing listings requires an explicit `registry refresh --allow-removals` after review. The worker retains the active revision and two other recent revisions.

Use `registry pin REVISION_ID` with an ID from `registry history` to switch to a retained revision and pause automatic updates. Correct the files, run `registry check`, then use `registry resume` and `registry refresh`. The authenticated metrics endpoint includes `ai_gateway_catalog_refresh_failed`, `ai_gateway_catalog_offerings` and the worker timestamp for task `catalog`.

## Measurements and isolation

A dispatched attempt records the resolved provider, model, listing, channel-specific ID and catalog revision at execution time. The worker reads completed workspace hours and consolidates call counts, successes, elapsed milliseconds and latency histograms per listing, operation and role. Late updates and deletions invalidate the affected hours. The reported p95 is the upper edge of a latency bin. The open-ended bin represents over 10 minutes.

The workspace view shows seven days of its own closed hours. Only an installation operator with database access can use `stats` to combine workspaces over 1–30 days. The aggregate tables carry no workspace, account, token, connection, job or request identity, prompts, content, endpoints or private model names. Benchmarks, undispatched attempts, unknown models and historical events without a verified binding stay out of the shared counters. The counters are operational summaries and do not affect routing.
