# Shipyard aliases

Each job has a stable alias ID and its own JSON Schema, usage history and model policy. These opt-in policies use the existing `openai` alias. They require structured output and reasoning support. Research also requires hosted web search and observable completed Codex search events.

| Shipyard task | Chat Completions model | Eligible models in order | Effort | Deadline |
| --- | --- | --- | --- | --- |
| `product_autofill` | [`shipyard-product-autofill`](shipyard-product-autofill.json) | `gpt-6-luna` → `gpt-6.1-terra` | low | 30 s |
| `product_description` | [`shipyard-product-description`](shipyard-product-description.json) | `gpt-6-luna` → `gpt-6.1-terra` | low | 30 s |
| `blog_research` | [`shipyard-blog-research`](shipyard-blog-research.json) | `gpt-6.1-terra` → `gpt-6.3-astra` | high | 240 s |
| `blog_drafting` | [`shipyard-blog-drafting`](shipyard-blog-drafting.json) | `gpt-6.3-astra` | high | 240 s |
| `blog_reviewing` | [`shipyard-blog-reviewing`](shipyard-blog-reviewing.json) | `gpt-6.3-astra` | xhigh | 240 s |

Product jobs can skip an unavailable Luna before dispatch. Each gets one answer attempt. Drafting and review stop if Astra is unavailable. Research can advance once to Astra after an empty, incomplete or schema-invalid answer or a missing search event. An invalid answer is withheld. A refusal, interrupted upstream request or exhausted budget stops execution. The research limit is 12 observed searches across attempts. There are no classifier or evaluator calls.

## Client integration

Map the server-selected task to the full model field. Keep task selection out of user data.

```ts
const model = `shipyard-${task.replaceAll("_", "-")}`
```

- Use this value directly in `POST /v1/chat/completions`. Keep the existing bearer token, messages and original `response_format.json_schema`. Omit account selectors, concrete model suffix, `X-AI-Provider`, `reasoning_effort`, `routing_task` and `task_id`. The aliases select effort, including low for autofill.
- Include `web_search_options: {}` only for `blog_research`. Require at least one completed search for research and zero for every other task. Use non-streaming requests.
- Request `X-AI-Trace: true`. Include `routing` in the client's response parser. Check that `routing.requested` equals the full requested alias, the trace ID matches the `X-AI-Trace-ID` response header, and the top-level `model` matches the requested name and the final successful attempt's model belongs to the task's allowed set above. Keep the existing completion, refusal, JSON and editorial checks.
- The saved output schemas enforce application length and shape limits independently of the generation schemas. For example, research angles stop at 500 characters. Shipyard still verifies HTTPS sources, evidence, publication criteria and factual accuracy. Recheck these files when Shipyard's validators change.
- Preflight the same request at `POST /v1/chat/completions/validate` and check `valid`, `eligible_candidates`, `validation.supported` and `classification_required`. Preflight does not run inference. Send application acceptance through `POST /v1/feedback` after local checks if desired.

## Reapply a policy

The JSON files are examples for the workspace owner. They contain no credentials and are never loaded automatically. Use an existing workspace with the nested alias and model IDs above, or adjust them to match the local catalog. From the repository root, set `WORKSPACE` and `REVISION` to the workspace ID and current revision. Preview a single policy before saving it.

Install the shared internal `openai` alias first if you do not already have it. In [openai.json](../openai.json), replace `first` and `second` with the two account names. Preview it, then repeat with `--apply` and use the returned revision for the next change.

```sh
docker compose exec -T router router-admin --workspace "$WORKSPACE" apply-alias openai --revision "$REVISION" < examples/openai.json
```

```sh
name=shipyard-blog-research
docker compose exec -T router router-admin --workspace "$WORKSPACE" apply-alias "$name" --revision "$REVISION" < "examples/shipyard/$name.json"
```

Add `--apply` after the revision to save the policy. Use the returned revision for the next change. An unchanged policy leaves the revision intact. Run the offline regression tests with `bash scripts/test-postgres.sh -q -k shipyard`.
