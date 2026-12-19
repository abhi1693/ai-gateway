# AI Router HTTP contract, v1

A client owns a logical job, its idempotency key and application acceptance. The router authenticates the caller, selects an allowed target, enforces configured checks and records provider usage. Versioning is in the URL. Within v1, clients should accept additional response fields and unfamiliar error codes. Changes to existing field types, required request fields or retry semantics require a compatibility review and migration guidance. The generated workspace client covers browser management endpoints separately.

## Calling a route

Every endpoint below requires one `Authorization: Bearer …` header with a workspace API token. Use HTTPS outside loopback. Keep the token in the calling service. Use `Content-Type: application/json` for POST. Successful JSON responses and controlled errors have `Cache-Control: no-store`.

| Operation | Result |
| --- | --- |
| `GET /v1/models` | OpenAI model list for this token. Each entry has `id`, `object`, `created` and `owned_by`. By default pool members appear under the pool. `X-AI-Provider: name` narrows discovery to one permitted connection. |
| `OPTIONS /v1/chat/completions` | The text chat request fields and limits. With `?model=route/name` or a qualified model ID, inspect `common_parameters`, `common_reasoning_efforts` and `variants`. |
| `POST /v1/chat/completions/validate` | Check the exact intended chat payload. No inference, classifier call, evaluation or answer reservation. Can refresh catalogs and quota. Check the HTTP status **and** `valid`. |
| `POST /v1/chat/completions` | One chat response or an SSE stream. A named policy may call more than one upstream. |
| `GET /v1/traces` | The latest 50 admitted requests for this credential under the current grants and workspace revision. `data` contains summaries, `quality` aggregates caller feedback. |
| `POST /v1/feedback` | Replace a rating on a completed trace belonging to this credential. Send `trace_id` and boolean `accepted`. Optional `score` is between zero and one. See [feedback reasons](../README.md#traces-and-application-feedback). |
| `GET /v1/models?purpose=decision` and `POST /v1/systemone` | Standalone decisions on permitted decision connections. Use `OPTIONS /v1/systemone` for fields and question types. Route-only tokens cannot call these directly. |

Use `provider/<connection>/<model>`, `pool/<pool>/<model>` or `route/<name>`. A provider model ID may contain slashes. An unqualified provider ID requires exactly one target selector such as `X-AI-Provider`. A route already includes its target. Tokens restricted to named routes must use a granted route. Use the ID as returned by discovery, without parsing the model suffix into segments.

Chat accepts up to 1 MiB of JSON and 1,024 text messages with role `system`, `developer`, `user` or `assistant`. Tools and multipart content are unsupported. Omit unsupported sampling and reasoning fields. `reasoning_effort: "none"` is an explicit level. Omitting the field leaves the choice to the policy or provider. `max_tokens` and `max_completion_tokens` are mutually exclusive.

A model listing indicates access. `OPTIONS` shows policy and advertised capabilities. Each variant represents a combination, and `unconfirmed_features` need testing with the provider. Preflight covers request shape and current eligibility, with `error`, `eligible_candidates`, `classification_required`, `measurement`, `validation` and `limits` when applicable. A successful preflight cannot reserve a slot, guarantee provider support or predict a model's answer. Refresh it after a policy or catalog change.

## An example client

Use a job ID created and saved **before** calling the router. Reuse it across worker restarts. The example targets a named route chosen by the operator and asks for a small structured result. The caller supplies the acceptance function and handles its own job state.

```python
import os
import httpx
from openai import OpenAI
from pydantic import BaseModel, ConfigDict

class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str

def classify(job_id, text, accept):
    base = os.environ["AI_BASE_URL"].rstrip("/")  # Include /v1
    token = os.environ["API_TOKEN"]
    model = os.environ["AI_ROUTE"]  # e.g. route/classify
    headers = {"Authorization": f"Bearer {token}"}
    schema = Answer.model_json_schema()
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": schema},
        },
    }
    with httpx.Client(base_url=base, headers=headers, timeout=30) as api:
        options = api.options("chat/completions", params={"model": model})
        options.raise_for_status()
        preview = api.post("chat/completions/validate",
                           json={**payload, "validation_schema": schema})
        preview.raise_for_status()
        if not preview.json()["valid"]:
            raise ValueError(preview.json()["error"])
        with OpenAI(api_key=token, base_url=base, max_retries=0, timeout=120) as client:
            reply = client.chat.completions.create(
                **payload, extra_body={"validation_schema": schema},
                extra_headers={"Idempotency-Key": job_id, "X-AI-Trace": "true"},
            )
        trace = reply.routing
        if trace["requested"] != model or trace["outcome"] != "completed":
            raise RuntimeError("Unexpected route or outcome")
        choice, = reply.choices
        if choice.finish_reason != "stop" or choice.message.refusal:
            raise RuntimeError("Incomplete response")
        result = Answer.model_validate_json(choice.message.content)
        return trace["trace_id"], reply.model, result, accept(text, result)
```

Persist the outcome before acknowledging the job. Submit feedback independently with the returned trace ID. A failed feedback request must never trigger regeneration. In a high-volume client, reuse connections and run discovery during integration or configuration changes. Only run per-request preflight when it adds useful information.

## Delivery and accounting

* JSON uses `object: chat.completion`, `id`, `created`, `model` and indexed `choices` containing `message` and `finish_reason`. The top-level model identifies the returned model. For a named route, compare `routing.requested` with the requested route and enforce any application allowlist on the selected model. Treat refusal, truncation and content filtering as separate outcomes.
* `response_format` guides generation. A named route can enforce local `validation_schema` separately. [Local checks](../README.md#validate-answers-before-delivery) use a bounded schema subset. A provider accepting a schema does not guarantee local enforcement. The application must verify facts, exact quotes, supported claims and domain rules. A completed search event establishes that a search ran.
* `X-AI-Trace: true` adds `routing` on JSON execution results. Save `X-AI-Trace-ID` on admission. Early rejections may have no persisted trace. `usage` covers the returned answer. `routing.total_tokens` covers all dispatched attempts, classifiers and evaluators. Missing totals and unpriced costs are unknown. A subscription's estimated marginal cost for admission is separate from a measured dollar charge.
* Request `stream: true` for SSE. Use `stream_options: {"include_usage": true}` for usage when supported. Parse `data:` frames, join deltas by choice index, check the finish reason and require the final `[DONE]`. An in-band `error` or early EOF means delivery failed even after HTTP 200. Discard partial results. Validated routes buffer until checks pass. For streaming, use the trace header and history for full accounting.
* A saved policy can escalate a failed local check within its attempt and call limits. Refusals, validation work exhaustion, ambiguous transport errors and provider failures do not trigger implicit answer retries. Each dispatched call can consume quota. Cancellation stops local work and requests upstream interruption where possible. A provider may already have billed the request.

## Correlating requests

Keep the response header `X-Request-ID` for operational diagnosis. It is a router-generated 16-character hexadecimal value, including on controlled rejections. An admitted generation also returns `X-AI-Trace-ID`, a 32-character hexadecimal ID. Use the trace ID for feedback and [workspace monitoring](monitoring.md). Neither ID grants access or provides idempotency. An HTTP 200 stream can still fail in-band. Wait for the completion marker and run your own output checks before reporting acceptance.

## Errors and retry decisions

Controlled failures have `{"error":{"code":"…","type":"…","message":"…"}}`. Use `error.code` for decisions. Human-readable messages may change. `X-Should-Retry: false` prevents automatic replay in clients that honor it. Disable transparent retries on model calls in the SDK, HTTP proxy and job runner.

| Status | Examples | Caller action |
| --- | --- | --- |
| 400, 413, 415, 422 | `unsupported_reasoning_effort`, `unsupported_validation_schema`, `request_too_large`, `expected_json`, `provider_rejected_request` | Check options, payload and preflight before changing the request. |
| 401, 403 | `invalid_api_key`, `route_required`, `streaming_disabled` | Check token validity, identity and grants. |
| 404, 405 | `route_not_found`, `model_not_found`, `endpoint_not_found`, `method_not_allowed` | Refresh discovery under the same credential and check the path or method. |
| 409 | `duplicate_request`, `workspace_changed`, `execution_expired`, `trace_not_completed` | Reconcile the original job or refresh authorization. A previous step may have consumed usage. |
| 429 | `provider_busy`, `project_limit`, `token_budget_pending`, `quota_unavailable`, `route_call_limit` | Respect `Retry-After` when present. Check whether the limit is temporary, a budget gate or an incompatible request. |
| 502 | `output_validation_failed`, `invalid_provider_response`, `provider_unavailable` | Withhold the result. Inspect the failed attempt and usage before deciding whether to start another job. |
| 503, 504 | `model_catalog_unavailable`, `no_eligible_model`, `configuration_unavailable`, `route_deadline_exceeded`, `provider_timeout` | Inspect readiness, eligibility, traces and upstream health. Treat missing acknowledgement as an unknown outcome. |

Use one nonblank printable ASCII `Idempotency-Key` of at most 128 characters per logical generation. Admission records a keyed digest in PostgreSQL for 24-hour duplicate protection on the **same credential**, even across restarts. A repeated key returns `409 duplicate_request` once it reaches duplicate checking. Earlier auth, capacity or policy checks can reject it first. No answer is stored for replay. Rotation, a different credential, expiry or restoring an earlier database snapshot can remove this protection. Do not rotate tokens or create new keys to resolve an ambiguous timeout. This mechanism cannot guarantee exactly-once provider delivery.
