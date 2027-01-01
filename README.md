<p align="center">
  <a href="https://wardnai.dev"><img src="frontend/src/ui/wardn-ai.svg" width="88" alt="Wardn AI"></a>
</p>

<h1 align="center">AI Gateway</h1>

<p align="center">
  <strong>One API for cloud models, local inference and AI subscriptions.</strong><br>
  A self-hosted, OpenAI-compatible gateway for applications and agents.
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#providers">Providers</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="https://docs.wardnai.dev/api-gateway/">Documentation</a> ·
  <a href="https://docs.wardnai.dev/api-gateway/api-reference/">API reference</a>
</p>

<p align="center"><a href="benchmarks/">Gateway benchmarks and raw results</a></p>

<p align="center">
  <a href="https://github.com/abhi1693/ai-gateway/actions/workflows/ci.yml"><img src="https://github.com/abhi1693/ai-gateway/actions/workflows/ci.yml/badge.svg?branch=master" alt="CI"></a>
  <a href="https://sonarcloud.io/dashboard?id=abhi1693_ai-gateway"><img src="https://sonarcloud.io/api/project_badges/measure?project=abhi1693_ai-gateway&amp;metric=alert_status" alt="Sonar Quality Gate"></a>
</p>

Choose which models your applications can use, what counts as a valid answer and how much each team can spend. AI Gateway enforces those decisions on your infrastructure. Change providers or roll back a model without redeploying your apps.

[![AI Gateway activity dashboard with request volume, latency, spend and cache hits](.github/assets/activity.png)](https://docs.wardnai.dev/api-gateway/monitoring/activity/)

## Features

### Choose the model for each request

- **[Intent routing](https://docs.wardnai.dev/api-gateway/routing/intent-routing/)** identifies the task behind a prompt and applies the model preferences you set for that task.
- **[Smart routing](https://docs.wardnai.dev/api-gateway/routing/smart-routing/)** filters out models that miss your requirements, then ranks the rest. Set your own [weights for quality, price, latency, reliability and throughput](https://docs.wardnai.dev/api-gateway/routing/smart-routing/custom-score/).
- **[Model aliases](https://docs.wardnai.dev/api-gateway/routing/model-aliases/)** keep model IDs stable across releases. Share [model pools](https://docs.wardnai.dev/api-gateway/routing/nested-aliases/) across workloads, [roll out a candidate](https://docs.wardnai.dev/api-gateway/routing/controlled-rollout/) to a fraction of live traffic and [restore a previous version](https://docs.wardnai.dev/api-gateway/routing/model-aliases/#restore-a-previous-version).

### Recover from outages and unusable answers

- **[Load balancing](https://docs.wardnai.dev/api-gateway/routing/load-balancing/)** distributes requests across accounts and models. **[Failover](https://docs.wardnai.dev/api-gateway/routing/failover/)** controls which errors trigger a retry, how many attempts are allowed and whether a conversation stays on a working backup.
- **[Request validation](https://docs.wardnai.dev/api-gateway/api-reference/chat/validate-chat-completion/)** checks routing and permissions before inference. **[Output validation](https://docs.wardnai.dev/api-gateway/monitoring/provider-calls/#why-http-200-can-appear-beside-failed)** can reject a reply that violates your schema even when the provider returns HTTP 200.
- **[Request traces](https://docs.wardnai.dev/api-gateway/monitoring/request-traces/)** show the time spent on each attempt, the reason for a retry and the model that answered. Attach [feedback from your application](https://docs.wardnai.dev/api-gateway/monitoring/application-feedback/) to the same trace.

### Set spending limits and verify the bill

- **[Workspace roles](https://docs.wardnai.dev/api-gateway/access-control/roles/)** separate administration from everyday use. Give each application a [scoped token](https://docs.wardnai.dev/api-gateway/access-control/manage-tokens/) with its own model access, [rate limit and token budget](https://docs.wardnai.dev/api-gateway/access-control/rate-limits/). Apps never need the provider keys.
- **[Budgets](https://docs.wardnai.dev/api-gateway/budgets-and-costs/budget-scopes-and-policies/)** enforce spending limits across workspaces and individual apps. Set separate [ChatGPT subscription limits](https://docs.wardnai.dev/api-gateway/budgets-and-costs/subscription-limits/) for each usage window.
- **[Response caching](https://docs.wardnai.dev/api-gateway/caching/response-caching/)** reuses answers and combines identical requests arriving together. **[Provider prompt caching](https://docs.wardnai.dev/api-gateway/caching/provider-prompt-caching/)** reuses shared instructions across different requests.
- **[Cost accounting](https://docs.wardnai.dev/api-gateway/budgets-and-costs/call-costs-and-pricing-details/)** breaks down charges by provider call. [Reprice usage at negotiated rates](https://docs.wardnai.dev/api-gateway/budgets-and-costs/cost-corrections-and-repricing/) and [reconcile totals against provider statements](https://docs.wardnai.dev/api-gateway/budgets-and-costs/provider-statement-reconciliation/).
- **[Model details](https://docs.wardnai.dev/api-gateway/models/model-details/)** show public prices, supported parameters and retirement notices. The worker downloads public prices only from [AI Model Catalog](https://models.wardnai.dev/). It checks for changes every five minutes and verifies the index every 15 minutes by default. See the [sync settings](catalog/README.md#sync-public-model-data) to use your own catalog or disable it.

### Build and test in the same workspace

Use the [Playground](https://docs.wardnai.dev/api-gateway/playground/) to test prompts, [search the web](https://docs.wardnai.dev/api-gateway/playground/web-search/), [edit images](https://docs.wardnai.dev/api-gateway/playground/image-generation-and-editing/) and generate [speech](https://docs.wardnai.dev/api-gateway/playground/audio-generation-and-text-to-speech/) or [video](https://docs.wardnai.dev/api-gateway/playground/video-generation/). The [request inspector](https://docs.wardnai.dev/api-gateway/playground/request-response-inspector/) shows the JSON sent to the gateway and the response your code will receive.

The [inference API](https://docs.wardnai.dev/api-gateway/api-reference/) supports Chat Completions, [Responses](https://docs.wardnai.dev/api-gateway/api-reference/responses/create-response/), [Messages](https://docs.wardnai.dev/api-gateway/api-reference/messages/create-message/), [embeddings](https://docs.wardnai.dev/api-gateway/api-reference/embeddings-and-ranking/create-embeddings/) and [reranking](https://docs.wardnai.dev/api-gateway/api-reference/embeddings-and-ranking/rerank-documents/). Run long tasks as [background jobs](https://docs.wardnai.dev/api-gateway/api-reference/jobs/create-job/) or submit independent requests in [batches](https://docs.wardnai.dev/api-gateway/batch-processing/).

## Providers

Mix [15 built-in providers](https://docs.wardnai.dev/api-gateway/providers/) in one workspace. Connect multiple accounts per provider and route traffic across them.

| Hosted provider | Connection options |
| :--- | :--- |
| [OpenAI](https://docs.wardnai.dev/api-gateway/providers/openai/) | API key or ChatGPT subscription via Codex |
| [Anthropic](https://docs.wardnai.dev/api-gateway/providers/anthropic/) | Claude Developer API key |
| [Google Gemini](https://docs.wardnai.dev/api-gateway/providers/gemini/) | Gemini API key or Google OAuth with a Cloud project |
| [xAI](https://docs.wardnai.dev/api-gateway/providers/xai/) | API key or Grok subscription via device sign-in |
| [OpenRouter](https://docs.wardnai.dev/api-gateway/providers/openrouter/) | Existing API key or OAuth to authorize a new key |
| [Cerebras](https://docs.wardnai.dev/api-gateway/providers/cerebras/) | API key for streaming chat, reasoning and function calls |
| [DeepSeek](https://docs.wardnai.dev/api-gateway/providers/deepseek/) | API key for chat and reasoning models |
| [Fireworks AI](https://docs.wardnai.dev/api-gateway/providers/fireworks/) | API key for serverless models or dedicated deployments |
| [Groq](https://docs.wardnai.dev/api-gateway/providers/groq/) | API key for language and speech models |
| [Mistral AI](https://docs.wardnai.dev/api-gateway/providers/mistral/) | API key for language, vision and audio models |
| [Together AI](https://docs.wardnai.dev/api-gateway/providers/together/) | API key for hosted open models |
| [TypeSafe](https://docs.wardnai.dev/api-gateway/providers/typesafe/) | API key for Jev classification and routing decisions |

| Self-hosted provider | What to connect |
| :--- | :--- |
| [Ollama](https://docs.wardnai.dev/api-gateway/providers/ollama/) | An Ollama server running your local models |
| [LM Studio](https://docs.wardnai.dev/api-gateway/providers/lmstudio/) | The local API server in LM Studio |
| [vLLM](https://docs.wardnai.dev/api-gateway/providers/vllm/) | Your deployment’s OpenAI-compatible endpoint |

## Quick start

Already running AI Gateway? [Send your first API request](https://docs.wardnai.dev/api-gateway/getting-started/api-request/) with cURL, Python or TypeScript.

For a fresh install, you’ll need Git, Bash, OpenSSL and Docker Compose v2. Register a public ZITADEL client with PKCE (S256) and set the redirect URL to `http://localhost:4501/auth/callback`.

Run these commands in Bash. Enter your ZITADEL issuer URL and client ID when prompted.

```bash
git clone --depth 1 https://github.com/abhi1693/ai-gateway.git &&
cd ai-gateway &&
bash docs/quickstart.sh &&
docker compose up --build --wait router worker
```

> **Back up the generated `.env` securely.** It contains the key needed to decrypt saved provider credentials.

Open [AI Gateway](http://localhost:4501/), sign in and create your organization. [Connect a provider and try the Playground](https://docs.wardnai.dev/api-gateway/#connect-a-provider) to check that your model replies.

## Project resources

[Deployment](deploy/README.md) · [Contributing](CONTRIBUTING.md) · [API generation](CONTRIBUTING.md#regenerate-api-contracts) · [Security](SECURITY.md) · [Accessibility](ACCESSIBILITY.md) · [MIT license](LICENSE)
