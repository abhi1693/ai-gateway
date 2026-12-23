# AI Gateway HTTP contract, v1

A client owns a logical job, its idempotency key and application acceptance. The router authenticates the caller, selects an allowed target, enforces configured checks and records provider usage. Versioning is in the URL. Within v1, clients should accept additional response fields and unfamiliar error codes. Changes to existing field types, required request fields or retry semantics require a compatibility review and migration guidance. The generated workspace client covers browser management endpoints separately.

## Calling an alias

Supply one workspace API token in `Authorization: Bearer …`. Anthropic Messages, token counting and Message Batches also accept the token in `x-api-key` instead. Use HTTPS outside loopback. Keep the token in the calling service. Use `Content-Type: application/json` for POST. Successful JSON responses and controlled errors have `Cache-Control: no-store`.

| Operation | Result |
| --- | --- |
| `GET /v1/models` | Token-scoped OpenAI model list. Each entry includes `id`, `object`, `created`, `owned_by` and `is_alias`. `X-AI-Provider: name` narrows discovery to a permitted account. |
| `GET /v1/models/{model_id}` | Retrieve one visible catalog entry by exact ID. The same purpose and provider filters apply. Hidden and unknown IDs return 404. |
| `GET /v1/models?purpose=embedding` | List authorized embedding IDs. Use the same query parameter on single-model retrieval. |
| `POST /v1/images/variations` | Create one variation from one source image without supplying a prompt. |
| `POST /v1/images/edits` | Edit a source image with optional references and a mask where supported. |
| `POST /v1/images/generations` | Generate one inline image from a prompt using a permitted model or alias. |
| `WS /v1/realtime` | [Realtime voice or streaming transcription](#realtime-websocket) on a direct connection. |
| `POST /v1/audio/translations` | Translate one audio file into English using an authorized model or alias. |
| `POST /v1/audio/transcriptions` | Transcribe one multipart audio file using a permitted model or alias. Returns JSON or plain text. |
| `POST /v1/audio/speech` | Synthesize text and return a binary MP3 or WAV file. |
| `POST /v1/messages/batches` | Queue [Message Batches](#message-batches) across authorized chat models and aliases. |
| `POST /v1/uploads` | [Upload a batch file in parts](#multipart-batch-uploads). |
| `POST /v1/batches` | Queue a group of non-streaming Chat Completions requests. See [bulk inference](#bulk-inference). |
| `POST /v1/rerank` | Rank text documents against a query and return their original indices and relevance scores. |
| `POST /v1/moderations` | Classify text or supported inline images and return category decisions and scores. |
| `POST /v1/responses/compact` | [Compact conversation history](#compact-conversation-history) for reuse with a text model or alias. |
| `POST /v1/conversations` | [Create a conversation](#conversations) and reuse history across compatible Responses models. |
| `POST /v1/responses/{response_id}/cancel` | Cancel a [background response](#background-responses). |
| `GET /v1/responses/{response_id}/input_items` | List [saved response inputs](#stored-responses) with cursor pagination. |
| `GET /v1/responses/{response_id}`, `DELETE /v1/responses/{response_id}` | [Read or delete a saved response](#stored-responses) using the token that created it. |
| `POST /v1/embeddings` | Return indexed vectors for a single input or a batch, with input usage. |
| `OPTIONS /v1/chat/completions` | The text chat request fields and limits. With `?model=name` or a qualified model ID, inspect `common_parameters`, `common_reasoning_efforts` and `variants`. |
| `POST /v1/chat/completions/validate` | Check the exact intended chat payload. No inference, classifier call, evaluation or answer reservation. Can refresh catalogs and quota. Check the HTTP status **and** `valid`. |
| `GET /v1/chat/completions` | List [stored Chat Completions](#stored-chat-completions) for the current token. |
| `POST /v1/chat/completions` | One chat response or an SSE stream. A named policy may call more than one upstream. |
| `GET /v1/traces` | The latest 50 admitted requests for this credential under the current grants and workspace revision. `data` contains summaries, `quality` aggregates caller feedback. |
| `GET /v1/traces/{trace_id}` | Retrieve one summary by `X-AI-Trace-ID` under the same permissions as the list, including records outside the latest 50. Returns the summary directly. Unknown, inaccessible and expired IDs return 404. Retention is 30 days. |
| `POST /v1/feedback` | Replace a rating on a completed trace belonging to this credential. Send `trace_id` and boolean `accepted`. Optional `score` is between zero and one. See [feedback reasons](../README.md#traces-and-application-feedback). |
| `POST /v1/videos`, `GET /v1/videos` | [Generate and list videos](#video-generation). Poll or delete by ID and download MP4 content. |
| `GET /v1/models?purpose=image` or `GET /v1/models?purpose=video` | Only permitted targets with the requested output capability. The response can be empty. Check model-specific options before dispatch. |
| `GET /v1/models?purpose=decision` and `POST /v1/systemone` | Standalone decisions on permitted decision connections. Use `OPTIONS /v1/systemone` for fields and question types. Alias-only tokens cannot call these directly. |

Pass the discovered `id` unchanged. A direct ID is `<account>/<model>` with `is_alias: false`. Everything after the first slash is the provider's model ID. A published alias is a bare name with `is_alias: true`. An alias-restricted token can invoke only a granted entry alias. A nested alias does not confer direct access to itself or its provider accounts. Do not send a provider selector with an alias.

```json
{
  "object": "list",
  "data": [
    {"id": "mummy/gpt-6.3-astra", "object": "model", "created": 0, "owned_by": "mummy", "is_alias": false},
    {"id": "research", "object": "model", "created": 0, "owned_by": "router", "is_alias": true}
  ]
}
```

Clients can group choices by `is_alias`. Internal aliases are omitted from the listing.

Chat accepts up to 1,024 messages with role `system`, `developer`, `user` or `assistant`. The text limit is 1 MiB. A user message may include [inline files](#files-and-conversation-history). Direct Claude chat supports client-side function calls. Multipart form uploads are unsupported. Omit unsupported sampling and reasoning fields. `reasoning_effort: "none"` is an explicit level. Omitting the field leaves the choice to the policy or provider. `max_tokens` and `max_completion_tokens` are mutually exclusive.

A model listing indicates access. `OPTIONS` shows policy and advertised capabilities. Each variant represents a combination, and `unconfirmed_features` need testing with the provider. Preflight covers request shape and current eligibility, with `error`, `eligible_candidates`, `classification_required`, `measurement`, `validation` and `limits` when applicable. A successful preflight cannot reserve a slot, guarantee provider support or predict a model's answer. Refresh it after a policy or catalog change.

## Rerank documents

Use `GET /v1/models?purpose=rerank` to find authorized models and aliases. Use the returned ID in place of `search-ranker` below.

```sh
curl "$GATEWAY_ORIGIN/v1/rerank" \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"model":"search-ranker","query":"Where is the Louvre?","documents":["Rome is in Italy.","The Louvre is in Paris."],"top_n":1}'
```

An example response for that alias is

```json
{"id":"rerank-example","model":"search-ranker","results":[{"index":1,"relevance_score":0.94}]}
```

Each index refers to the original zero-based position. The gateway sorts results by descending score. Scores depend on the model. Set `return_documents` to `true` to include the original text as `document.text`. The default is false. Omit `top_n` for all documents or supply an integer from 1 through the document count. Requests accept a nonempty query and 1–1,000 nonempty strings within the 1 MiB text limit. Provider limits may be lower. Streaming and structured documents are unsupported.

The gateway uses [OpenRouter’s rerank catalog](https://openrouter.ai/api/v1/rerank/models), [Fireworks](https://docs.fireworks.ai/api-reference/rerank-documents), [Together AI dedicated deployments](https://docs.together.ai/docs/inference/embeddings/rerank), and [vLLM scoring servers](https://docs.vllm.ai/en/latest/models/pooling_models/scoring/). Compatible providers can declare `type: reranking`, `capabilities.rerank: true`, or `/v1/rerank` in the model’s `supported_endpoints`. Only use a provider authorized to process the query and all supplied documents.

## Moderation

List permitted targets with `GET /v1/models?purpose=moderation`. Check `GET /v1/models/{model_id}?purpose=moderation` for input modalities. Send a returned model or alias ID with one string or a batch of up to 128 nonempty strings. Each string receives one result in input order.

```sh
curl "$GATEWAY_ORIGIN/v1/moderations" \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"model":"safety","input":["Hello","Good morning"]}'
```

Replace `safety` with a permitted alias or direct ID. [OpenAI Omni Moderation](https://developers.openai.com/api/docs/guides/moderation) also accepts a single multimodal input containing text and inline `image_url` parts. Use data URLs under the gateway's [file limits](#files-and-conversation-history). Remote URLs are rejected. [Mistral Moderation](https://docs.mistral.ai/studio/safety-moderation) accepts text. Compatible servers can advertise `/v1/moderations` in `supported_endpoints` or mark a model with `type: moderation`.

Results retain provider-specific `categories` and `category_scores`. If a provider omits `flagged`, the gateway sets it when any category is true. This endpoint only classifies the supplied content. Clients decide what to do with the result. Calls are non-streaming and require a target compatible with the token's usage-reporting policy.

## Realtime WebSocket

Open a server-side WebSocket to `/v1/realtime?model=<connection>/<upstream-model>` with the gateway bearer token in the upgrade request. Use a direct account with permission to run that model. For a bare model name you can also send `X-AI-Provider`. A session stays on one provider and model. Reconnect to change either one.

This example uses Python with `websockets>=15` and an OpenAI API connection named `studio`.

```python
import asyncio
import json
import os
from websockets.asyncio.client import connect

async def main():
    url = os.environ["GATEWAY_WS_URL"].rstrip("/") + "/v1/realtime?model=studio/gpt-realtime-2.1-mini"
    headers = {"Authorization": "Bearer " + os.environ["GATEWAY_TOKEN"]}
    async with connect(url, additional_headers=headers) as socket:
        print(json.loads(await socket.recv())["type"])
        await socket.send(json.dumps({
            "type": "response.create",
            "response": {"instructions": "Say hello.", "output_modalities": ["text"]},
        }))
        async for raw in socket:
            event = json.loads(raw)
            if event["type"] == "response.output_text.delta":
                print(event["delta"], end="")
            if event["type"] in {"response.done", "error"}:
                break

asyncio.run(main())
```

Set `GATEWAY_WS_URL` to the gateway origin, for example `wss://gateway.example.com`. Keep credentials out of URLs. This route does not issue browser credentials or negotiate WebRTC.

| Connection | Session |
| --- | --- |
| OpenAI API, xAI API, OpenRouter, custom OpenAI-compatible server | Use a model that accepts Realtime events. OpenRouter uses its alpha Realtime route. |
| Mistral | Streaming transcription through the audio transcription WebSocket. |
| vLLM | Streaming transcription. The gateway sends the initial model selection. |

Send JSON text frames using the provider's event format and audio encoding. Audio chunks use `input_audio_buffer.append` with base64 audio. Providers differ in turn detection, commit behavior, and output events. The gateway supports client function tools. Hosted tools, secondary transcription models, stored prompts, subscription connections and aliases are unsupported. Gemini Live and OpenAI Live use separate protocols.

Each session uses one project request and holds project, account and WebSocket capacity until it closes. The gateway limits frames to 1 MiB and sessions to one hour. Token policies with per-token RPM or token budgets are rejected. An enforced cost budget that requires a bounded API quote also blocks the session. The gateway aggregates usage from `response.done` events and records unknown cost when pricing or usage is insufficient. Authorization is checked again after connecting and every five seconds. Invalid events or revoked permissions close the stream with code 1008.

## Audio translation

Find permitted models and aliases with `GET /v1/models?purpose=translation`. Use the returned ID as `model`. The gateway accepts one multipart `file` up to 5 MiB. The default response is `{"text":"Good morning"}`. Set `response_format=text` for plain text. Output is English. Omit `language`. Streaming, prompts and timestamps are unsupported.

```sh
curl "$GATEWAY_ORIGIN/v1/audio/translations" \
  -H "Authorization: Bearer $API_TOKEN" \
  -F "model=$TRANSLATION_MODEL" -F "file=@speech.wav"
```

The gateway recognizes [OpenAI Whisper](https://developers.openai.com/api/docs/guides/speech-to-text) (`whisper-1`), [Together AI Whisper](https://docs.together.ai/docs/inference/transcription/translation) (`openai/whisper-large-v3`), and [Groq Whisper](https://console.groq.com/docs/speech-to-text) (`whisper-large-v3`). Compatible servers can list `/v1/audio/translations` in a model’s `supported_endpoints`. Dedicated vLLM servers can advertise it via OpenAPI. Transcription support alone does not qualify a model. Translation uses the existing audio transcription pricing and budget controls.

## Speech to text

List authorized targets with `GET /v1/models?purpose=transcription`. Retrieve details with `GET /v1/models/{model_id}?purpose=transcription`. Pass the returned ID as `model`. Use multipart form data with one non-empty `file` of at most 5 MiB. An optional lowercase two- or three-letter `language` code gives the provider a language hint.

```sh
curl "$GATEWAY_ORIGIN/v1/audio/transcriptions" \
  -H "Authorization: Bearer $API_TOKEN" \
  -F "model=$TRANSCRIPTION_MODEL" \
  -F "language=en" \
  -F "file=@recording.wav"
```

The default `response_format=json` returns `{"text":"Hello world"}`. Choose `response_format=text` for UTF-8 text. Streaming, timestamps, URL inputs and speaker labels are outside this endpoint's current scope. The gateway accepts WAV, MP3, FLAC, M4A, MP4, MPEG, MPGA, OGG, WebM, AAC and Opus uploads. The selected provider must support the recording's container and codec. The gateway forwards audio without transcoding and replaces the original filename.

[OpenAI](https://developers.openai.com/api/docs/guides/speech-to-text), [Groq](https://console.groq.com/docs/speech-to-text), [Mistral](https://docs.mistral.ai/api/endpoint/audio/transcriptions), Together and compatible servers use multipart transcription requests. [OpenRouter](https://openrouter.ai/blog/announcements/announcing-audio-apis/) uses a dedicated transcription catalog. [Gemini](https://ai.google.dev/gemini-api/docs/transcription) uses inline audio with the Interactions API and storage disabled. [xAI](https://docs.grok.com/developers/models/speech-to-text) uses the configured provider's `/stt` route. [vLLM](https://docs.vllm.ai/en/latest/serving/online_serving/speech_to_text/) can also advertise a dedicated transcription server through its OpenAPI schema.

Chat audio input alone does not qualify a model. Custom servers can declare `type: transcription` or list `/v1/audio/transcriptions` in `supported_endpoints`. Aliases with incompatible chat policies are excluded. The gateway bypasses response caching and keeps recordings and transcripts out of chat history and trace summaries. Usage can be unknown. Enforced budgets can block calls when the gateway cannot establish an upper bound.

## Text to speech

Choose a target from `GET /v1/models?purpose=speech`. Each entry lists known `voices` from upstream metadata or provider presets. Aliases list IDs shared by all eligible candidates. An empty list means no shared ID is known. Custom voice IDs can still be supplied. Use `GET /v1/models/{model_id}?purpose=speech` to check `voices`, `audio_formats`, `supported_parameters` and optional `speed_range` on a single capability variant. A model that can answer a chat question with audio may have no speech synthesis API.

```python
from pathlib import Path
from openai import OpenAI
import os

client = OpenAI(base_url=os.environ["GATEWAY_ORIGIN"].rstrip("/") + "/v1",
                api_key=os.environ["API_TOKEN"])
audio = client.audio.speech.create(
    model=os.environ["SPEECH_MODEL"],
    voice=os.environ["SPEECH_VOICE"],
    input="Your order is ready for pickup.",
    response_format="wav",
)
Path("pickup.wav").write_bytes(audio.content)
```

Supply `model`, `input` and a voice ID accepted by the selected provider. The gateway passes the voice through unchanged. Use a voice shared by all candidates in a failover alias. The default `response_format` is `mp3`. Select `wav` explicitly on WAV-only models. Use `speed` or `instructions` only where advertised. The gateway buffers and validates up to 5 MiB of audio before returning `audio/mpeg` or `audio/wav`. Only binary delivery (`stream_format="audio"`) is supported. Errors use the standard JSON envelope. Use `X-AI-Trace-ID` for tracing.

| Adapter | Speech delivery |
| --- | --- |
| [OpenAI](https://developers.openai.com/api/docs/guides/text-to-speech) | Listed GPT-4o mini TTS and TTS-1 models use the speech endpoint. Only the mini family accepts instructions. |
| [OpenRouter](https://openrouter.ai/docs/guides/overview/multimodal/tts) | The dedicated speech catalog supplies model-specific formats and options. |
| [Groq](https://console.groq.com/docs/text-to-speech/orpheus) | Orpheus returns WAV. |
| [Gemini](https://ai.google.dev/gemini-api/docs/speech-generation) | Native speech generation returns 24 kHz mono PCM, wrapped in WAV. |
| [Mistral](https://docs.mistral.ai/api/endpoint/audio/speech) and [xAI](https://docs.grok.com/developers/model-capabilities/audio/text-to-speech) | The gateway translates voice IDs and maps xAI requests to `/tts`. |
| [Together](https://docs.together.ai/docs/text-to-speech), [vLLM](https://docs.vllm.ai/projects/vllm-omni/en/latest/user_guide/examples/online_serving/text_to_speech/) and compatible servers | Listed TTS models and explicitly advertised speech endpoints use the OpenAI-compatible request. |

Aliases requiring text validation, search or generated-token limits are unavailable for speech. Binary audio providers may omit usage. The gateway records audio calls and rejects requests that require unavailable token reporting. A missing usage count does not mean a free call.

## Embeddings

Use a bearer token and choose a model or alias from `GET /v1/models?purpose=embedding`. The ordinary model list remains scoped to chat. For limits, known native dimensions and per-token pricing, request `GET /v1/models/{model_id}?purpose=embedding`.

```python
import os
from openai import OpenAI

client = OpenAI(base_url=os.environ["GATEWAY_ORIGIN"].rstrip("/") + "/v1",
                api_key=os.environ["API_TOKEN"])
result = client.embeddings.create(
    model=os.environ["EMBEDDING_MODEL"],
    input=["first document", "second document"],
    dimensions=256,
)
vectors = [item.embedding for item in result.data]
```

The [OpenAI embeddings request](https://developers.openai.com/api/reference/resources/embeddings/methods/create/) accepts a nonempty string, an array of strings, a token ID array or an array of token ID arrays. Batches contain up to 2,048 inputs. Token arrays allow up to 8,192 IDs each and 300,000 IDs per request. The provider enforces its own text tokenizer and model limits. The gateway accepts optional `user`, `dimensions` and `encoding_format` fields. Providers may restrict dimensions or input types. Raw HTTP defaults to `float`. Use `base64` for encoded float32 vectors. Responses are buffered, limited to 64 MiB and ordered by input index.

The gateway reads model types, tasks, capabilities, advertised endpoints and output modalities. A compatible server that returns opaque IDs without model metadata needs a matching registry entry or a supported discovery method. A chat endpoint alone does not establish embedding support.

| Connection | Discovery and delivery |
| --- | --- |
| OpenAI and compatible APIs | Listed embedding IDs and registry offerings use the connection’s `/embeddings` endpoint. |
| OpenRouter | Official connections use the [dedicated embedding catalog](https://openrouter.ai/api/v1/embeddings/models). |
| Gemini | The gateway checks Google’s model methods against the visible catalog and uses [Google’s OpenAI compatibility endpoint](https://ai.google.dev/gemini-api/docs/openai) for text embeddings. |
| Mistral, Together and Fireworks | The adapters recognize capability flags, model types and model kinds. Mistral receives [`output_dimension`](https://docs.mistral.ai/api/endpoint/embeddings) for a requested vector size. |
| Ollama | For a configured `/v1` base the adapter checks `/api/show` and uses [`/api/embed`](https://docs.ollama.com/api/embed) with truncation disabled. |
| LM Studio | The adapter matches [native embedding entries](https://lmstudio.ai/docs/developer/rest/list) and loaded IDs to the visible model list. |
| vLLM | The adapter recognizes embedding tasks. For a server exposing only embedding inference, the OpenAPI document can identify the available operation. |

Local metadata checks use the configured server and require the corresponding endpoints to be reachable through any reverse proxy. The gateway caches discovery separately from inference. Gemini, Ollama, LM Studio and Mistral accept text inputs through these adapters. The gateway converts floating point vectors to base64 when requested. Individual models can still restrict vector sizes.

Use a dedicated alias with pinned targets that share a vector space. Failover can select another eligible target. Equal dimensions alone do not guarantee comparable vectors. Chat-specific classifiers, output validation, evaluations and required search are incompatible. The gateway uses input-only reservations based on UTF-8 byte counts for text or exact counts for supplied token IDs. Actual charges use reported usage and applicable rates. Batches are sent as one request.

## Native SDK endpoints

For [OpenAI model retrieval](https://developers.openai.com/api/reference/resources/models/methods/retrieve/) or [Anthropic model retrieval](https://platform.claude.com/docs/en/api/models/retrieve), use a gateway ID from the model list. For example, request `GET /v1/models/research` for an alias or `GET /v1/models/a/m` for a direct model. Encoded slashes also work.

Send the gateway token as a bearer token or, for retrieval, in `x-api-key`. Use only one credential. Retrieval returns gateway catalog metadata. With `anthropic-version` or `x-api-key`, it also returns `type`, the gateway ID as `display_name`, and the Unix epoch as `created_at` for an unknown creation time. The gateway filters capabilities by access policy and omits provider lifecycle data.

Single-model responses for direct models and aliases include `supported_endpoints` and `capabilities`. Text models and published text aliases advertise Responses. Check the streaming capability before requesting events. Official OpenAI and Anthropic API connections also advertise their token-counting endpoints. Each capability entry describes one combination available to the caller. Choose one combination for a request. Identical combinations with the same pricing appear once. The list endpoint stays compact.

The top-level fields `context_length`, `architecture.input_modalities`, `architecture.output_modalities`, `top_provider.max_completion_tokens` and `reasoning_efforts` summarize values shared across all combinations. A summary is `null` when the value is unknown or varies. Check the individual combinations for details.

- `context_window` covers input and output together. `max_output_tokens` is the smallest known ceiling across the project, alias, model output and context limits. A long prompt can reduce the available output.
- `input_modalities`, `output_modalities` and `reasoning_efforts` describe advertised choices. An empty reasoning list means the caller cannot select a level.
- `streaming`, `structured_output` and `web_search` reflect feature permissions and known support. A `null` field means support or a limit is unknown.

The lookup uses [OpenRouter-style pricing](https://openrouter.ai/docs/api/api-reference/models/get-models) from the active gateway rate card. When all combinations share a price, read it once from the top-level `pricing` field. When prices differ, top-level `pricing` is `null` and each combination has its own `pricing` field. If pricing is unknown for every combination, only the top-level `pricing: null` appears. An explicit `"0"` means no metered charge for that unit.

```json
{
  "pricing": {
    "prompt": "0.000002",
    "completion": "0.00001",
    "input_cache_read": "0.000000125"
  }
}
```

Prices are decimal strings in USD per unit. In this example, a million ordinary input tokens cost $2 and a million output tokens cost $10. Cache reads, cache writes and internal reasoning also use per-token rates. The `request`, `image` and `web_search` fields apply per request, input image and provider search respectively. For long prompts, use the last `overrides` entry whose `min_prompt_tokens` is at most the prompt length. These default rates exclude specialized service tiers and may omit media or tool charges. They do not guarantee the final request cost.

Text aliases accept Chat Completions and Responses. Use `POST /v1/chat/completions/validate` to check a specific prompt and options. Discovery does not reserve funds or guarantee current availability.

Use the official Python clients with a gateway token and direct IDs from `GET /v1/models`. Set `GATEWAY_ORIGIN` to your gateway origin without a path. Set `OPENAI_TARGET` and `ANTHROPIC_TARGET` to the respective `connection/model` IDs. The OpenAI client needs the `/v1` suffix. The Anthropic client adds it automatically.

```python
import os
from anthropic import Anthropic
from openai import OpenAI

origin = os.environ["GATEWAY_ORIGIN"].rstrip("/")
token = os.environ["GATEWAY_TOKEN"]

with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    result = client.responses.create(
        model=os.environ["OPENAI_TARGET"], input="hi", max_output_tokens=256
    )
    print(result.output_text)

with Anthropic(base_url=origin, api_key=token, max_retries=0) as client:
    result = client.messages.create(
        model=os.environ["ANTHROPIC_TARGET"],
        messages=[{"role": "user", "content": "hi"}],
        max_tokens=256,
    )
    print(result.content)
```

| Route | Upstream | Behavior |
| --- | --- | --- |
| `POST /v1/responses` | Native Responses or translated chat | Accepts a string or inline input items. The gateway sends `store: false` to native Responses providers and omits the storage option on other transports. Set `store: true` to retain the result in the gateway and [continue from its ID](#continue-a-response). The project output limit applies when omitted. |
| `POST /v1/messages` | Anthropic Messages | Requires `messages` and `max_tokens`. Accepts `anthropic-version` values `2023-06-01` and `2026-10-21`, defaulting to the latter. |

Both native routes support text, inline base64 images, client-side function tools and JSON or `stream=True` events. The caller executes functions and supplies the next turn. To use a bare upstream model ID, set `X-AI-Provider` to its connection name. The workspace supplies the provider credential. The gateway never forwards the caller’s token.

Use a direct Anthropic API connection for Messages. For Responses, choose a direct text model or published text alias from the catalog.

- Native connections use the provider’s Responses endpoint. These include OpenAI, OpenRouter, xAI API keys, Groq, Mistral, DeepSeek, Fireworks, Together, vLLM, LM Studio, Ollama and compatible custom connections. The server must support the requested options. The gateway never retries a rejected native request on a different transport.
- Other compatible connections translate JSON replies and streaming events. For example, `client.responses.create(model="anthropic/claude-model", input="hi")` uses Messages when the connection named `anthropic` is an Anthropic API connection. Replace the example ID with one from your catalog. Gemini uses its Chat Completions interface. Subscription connections use their configured adapters.
- Translated requests support text and model-specific options. Function calls are available over Messages and compatible Chat Completions transports. Codex and Grok subscription adapters do not translate function calls. Use a native Responses connection for reasoning summaries or text verbosity. Input token counting still requires a compatible native counting endpoint.

These controls work on direct and alias requests, including background jobs. Availability depends on the selected model.

| Responses option | Gateway behavior |
| --- | --- |
| `reasoning.effort` | Use an advertised level. On Messages, `none` sends `thinking: {"type":"disabled"}` only when the model advertises that capability. |
| `text.format` | For `json_schema`, include an object-valued `schema` and a `name` of 1–64 letters, digits, underscores or hyphens. The gateway checks the option fields before queueing. Provider-specific schema keyword restrictions still apply. |
| `tool_choice` | Choose `auto`, `none`, `required`, a named function, or a subset such as `{"type":"allowed_tools","mode":"auto","tools":[{"type":"function","name":"lookup"}]}`. Declare each selected function once in `tools`. |
| `parallel_tool_calls` | Set to `false` to request at most one call. Use `allowed_tools` with `mode: "required"` to require a call from the subset. |

Native Responses requests keep the original tool list and selection. For translated requests, the gateway sends only the allowed subset and rejects calls outside it, including in streams.

Check `supported_endpoints` on the model detail route. Project permissions, token restrictions, feature flags, concurrency, output caps and cost budgets still apply. Responses and Messages bypass gateway response caching. Errors use sanitized gateway diagnostics. Unsupported fields, upstream conversation references, hosted tools and explicit prompt-cache writes are rejected. Use Chat Completions for gateway-managed search and aliases that require it.

### Responses through an alias

For a published alias named `research`, send `client.responses.create(model="research", input="hi")`. Omit `X-AI-Provider`. The gateway checks permissions and request options before selecting a provider. Each attempt uses the selected connection’s native or translated format. Nested aliases retain their limits, validation checks and retry policies.

If a retry is allowed, another eligible provider can receive the full input, including expanded history and attachments. Choose an alias whose destinations are approved for that data. The response shows the requested alias as `model`. With `store=True`, the gateway saves only the accepted answer. Use its ID as `previous_response_id` to continue.

To stream a reply, enable streaming on the alias and choose a model with streaming support.

```python
with client.responses.stream(model="research", input="hi", store=True) as stream:
    for event in stream:
        if event.type == "response.output_text.delta":
            print(event.delta, end="", flush=True)
    final = stream.get_final_response()
```

The gateway holds setup events until the provider starts answering. An eligible failure before that point can trigger failover. After output starts, an interruption ends the stream with an error. The gateway never appends a second provider’s answer. Aliases that require validation, review or final usage checks can buffer the answer and replay it as events after acceptance.

Aliases support background jobs. Input token counting requires a compatible direct connection.

### Stored Chat Completions

For any authorized direct chat model or workspace alias, set `store: true` on a streaming or non-streaming `POST /v1/chat/completions` request. The gateway saves the input messages, optional metadata and successful final answer locally for 24 hours. This includes inline attachments in the messages. Storage is off by default. Validation requests and failed generations do not create records.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    chats = client.chat.completions
    saved = chats.create(
        model=os.environ["OPENAI_TARGET"],
        messages=[{"role": "user", "content": "Say hello"}],
        store=True,
        metadata={"project": "demo"},
    )
    print(chats.retrieve(saved.id).choices[0].message.content)
    print(chats.messages.list(saved.id).data)
    chats.update(saved.id, metadata={"project": "reviewed"})
    chats.delete(saved.id)
```

| Operation | Behavior |
| --- | --- |
| `GET /v1/chat/completions` | List answers, optionally filtered by requested or returned `model` and exact tags such as `metadata[project]=demo`. |
| `GET /v1/chat/completions/{id}` | Retrieve the final completion and metadata. |
| `GET /v1/chat/completions/{id}/messages` | List the input messages for this completion. |
| `POST /v1/chat/completions/{id}` | Replace only `metadata`. Supply up to 16 string pairs, with keys up to 64 characters and values up to 512. An empty object clears the tags. |
| `DELETE /v1/chat/completions/{id}` | Delete the encrypted answer, messages and metadata. Usage accounting remains intact. |

With `stream: true`, each chunk carries the same gateway completion ID. Wait for `[DONE]` before retrieving the assembled answer. Include `stream_options: {"include_usage": true}` to request usage in the stream and saved answer. An interrupted upstream stream leaves no partial record. The gateway limits storage to 8 MiB of normalized stream frames. If the limit is exceeded or saving fails, the stream ends with an error instead of `[DONE]`. Usage may still be billed.

Both lists default to oldest first. Use `order=desc` for newest first, `limit` (1–100, default 20), and `after` with the previous page’s `last_id`. Large records can shorten a page. Follow `has_more` to continue. Use the original token with unchanged permissions and workspace revision. Reads, updates and deletion do not call a provider or extend the expiry.

### Automatic context compaction

Opt in on `POST /v1/responses` or `POST /v1/chat/completions` by adding a single `context_management` rule. Set `compact_threshold` to a positive integer below the model’s context window. Leave room for the summary prompt and output. Check `context_length` on the catalog entry when available.

```json
{
  "model": "research",
  "context_management": [{"type": "compaction", "compact_threshold": 24000}],
  "messages": [
    {"role": "user", "content": "Plan a trip to Lisbon."},
    {"role": "assistant", "content": "Here is a two-day plan."},
    {"role": "user", "content": "Make it three days."}
  ]
}
```

This short example stays below the threshold. For Chat Completions, use an authorized text model or alias. For Responses, use a text model or alias and supply `input` instead of `messages`. You can use `previous_response_id` or a gateway conversation to supply history. A background Responses request evaluates the rule when its worker runs.

The gateway checks its conservative routing estimate once before generation. The estimate uses serialized bytes plus allowances for message overhead and can exceed the provider's actual token count. When the threshold is reached, the gateway sends older turns through [the compaction route](#compact-conversation-history) using the same model or alias. It preserves user text, system and developer instructions, and the latest user turn. It applies the summary only if the estimated input shrinks. The original history must fit the summarizer’s limits. No mid-stream compaction events are emitted.

**Cost and latency.** A triggered summary is a separate inference request with its own usage, limits and budget checks. An alias can select different providers for the summary and answer. If summarization fails, the gateway returns that error without generating an answer. Validation requests never run a summary. Requests with a rule bypass response caching. Omit the field to disable this behavior.

For synchronous requests, `X-AI-Compaction` reports `skipped`, `applied`, `unchanged` or `failed`. When available, `X-AI-Compaction-Tokens` reports the summary's total token usage separately from the answer. The gateway keeps the original conversation intact. Saved foreground Responses capture the input used for generation.

Use plain text history. Media, function calls, tool definitions, output files, task routing overrides and per-request routing limits are unsupported with this option. For explicit control over the summary or a reusable encrypted item, use the endpoint below.

### Compact conversation history

Use `POST /v1/responses/compact` with a text model or alias advertised by the catalog. Supply a `model` and choose the history to summarize.

| Source | Request fields |
| --- | --- |
| Inline transcript | Send `input` as text or an array of items. |
| Gateway conversation | Send `conversation` alone to read the current history. |
| Saved gateway response | Send `previous_response_id` with optional `input` to append before summarizing. |

Optional `instructions` guide the summary for this request only. Compaction leaves the original history unchanged.

```json
{
  "model": "research",
  "input": [
    {"role": "user", "content": "Plan a two-day Lisbon trip."},
    {"role": "assistant", "content": "Day one covers Alfama. Day two covers Belém."}
  ],
  "instructions": "Keep the itinerary and any unresolved questions."
}
```

The gateway sends a summarization request through the selected chat route. Normal grants, alias policy, project limits, usage accounting and charges apply. The `response.compaction` result contains `usage` for that request and an `output` array with the original user text followed by one encrypted summary. User text remains readable. The encrypted item is specific to this gateway and requires the same token, permissions and workspace revision.

To continue, append a new user message to the returned array. Use it as `input` on a compatible Responses connection or text alias, or as `messages` on Chat Completions with a permitted model or alias. The gateway decrypts the summary into an assistant message before model selection and budget checks. The destination provider receives the retained text and summary. You can also compact the array again. To check the next turn before generation, use `POST /v1/chat/completions/validate` or, for an eligible OpenAI account, `POST /v1/responses/input_tokens`. Both routes expand the summary before checking the request.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    target = os.environ["OPENAI_TARGET"]
    compacted = client.responses.compact(model=target, input=history)
    next_turn = [*compacted.output, {"role": "user", "content": "Add a museum."}]
    reply = client.responses.create(model=target, input=next_turn)
```

Here `history` is a list of text messages like the example above. String function calls and results can also be summarized. Resolve outstanding tool calls first. Summaries can omit details. Keep the original history until you have checked the result. Short histories or long user messages may see little or no token savings.

This endpoint supports one compaction item per input, up to 1,024 items and a 1 MiB text request including the rendered summary prompt. It does not stream or accept media, provider-issued compaction tokens or private reasoning items.

To compact a saved turn, pass the ID from a `store: true` response or a completed background response.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    saved = client.responses.create(
        model=os.environ["OPENAI_TARGET"], input="Plan a two-day Lisbon trip.", store=True
    )
    compacted = client.responses.compact(
        model="research", previous_response_id=saved.id,
        instructions="Keep the itinerary and outstanding questions."
    )
```

Replace `research` with an authorized text model or alias. The gateway sends the expanded inputs and assistant text or function calls to the selected summarizer. That route may use a different provider from the original response. The saved ID, prior request instructions and private reasoning stay out of the summarization prompt. Use the original token and unchanged workspace permissions. Inaccessible, expired and deleted responses return 404. Unfinished, failed or cancelled background jobs return 409. Combining `conversation` and `previous_response_id` returns 400.

### Conversations

Create a conversation to keep text and function-call history across Responses requests. Each turn uses a direct model ID or a published text alias. You can change providers between turns. **The selected provider receives the conversation history**, including earlier messages and function results. Gateway conversation IDs, item IDs and conversation metadata stay local.

| Route | Behavior |
| --- | --- |
| `POST /v1/conversations` | Create an empty conversation or supply initial `items` and `metadata`. |
| `GET /v1/conversations/{id}` | Read the ID, creation time and metadata. |
| `POST /v1/conversations/{id}` | Replace metadata. Supply up to 16 string pairs, with keys up to 64 characters and values up to 512. |
| `DELETE /v1/conversations/{id}` | Delete the conversation and its history. Separately saved responses retain their own lifetime. |
| `POST /v1/conversations/{id}/items` | Append 1–20 items and return the added items. |
| `GET /v1/conversations/{id}/items` | List items newest first. Set `order=asc` for chronological order. Use `limit` (1–100, default 20) and `after` (previous page’s `last_id`). |
| `GET` or `DELETE /v1/conversations/{id}/items/{item_id}` | Retrieve or remove an individual item. |

Using the credentials and origin above, set `SECOND_TARGET` to another authorized Responses model.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    thread = client.conversations.create(metadata={"topic": "travel"})
    client.responses.create(
        model=os.environ["OPENAI_TARGET"], conversation=thread.id,
        input="I am visiting Lisbon for two days."
    )
    reply = client.responses.create(
        model=os.environ["SECOND_TARGET"], conversation=thread.id,
        input="Suggest one museum in that city."
    )
    print(reply.output_text)
    client.conversations.delete(thread.id)
```

The `conversation` field accepts an ID or `{"id":"conv_…"}`. Supplying it saves this turn’s inputs and final assistant messages or function calls even with `store: false`. Use `store: true` to save the complete response envelope separately. The gateway commits the turn after a completed or incomplete response, including the terminal event of a stream. Interrupted streams do not append a partial turn.

When continuing with `conversation` or `previous_response_id`, the gateway omits provider annotations and log probabilities from replayed messages. Assistant refusals remain identifiable in stored items and replay as assistant text. Return exactly one `function_call_output` for each pending `call_id` before sending another message. Parallel results can arrive in any order. Missing, duplicate or unmatched results fail before dispatch with HTTP 400 (`invalid_tool_history`).

Conversations support text messages, function calls and string function outputs. Inline media, item references and private reasoning state are excluded. Each request accepts up to 20 new items. The gateway checks the expanded history against the 1 MiB and 1,024-item limits and applies the selected model’s normal limits and budgets.

Encrypted history expires 24 hours after the last write. Access requires the original token, permissions and workspace revision. Send one turn at a time. If another write or deletion wins during inference, the gateway rejects the stale write with HTTP 409 or an in-stream error. Reload the history before deciding whether to retry. The provider may already have charged for inference.

### Background responses

Send `background: true` on `POST /v1/responses` with an authorized direct model or published text alias. The worker uses the same native or translated provider adapters and alias failover rules as a foreground request. One response ID covers all attempts. The worker applies current grants, model availability, limits and budgets at execution time. No upstream background API is required. Use non-streaming inline input. You can supply `previous_response_id` to continue a completed response. Omit `conversation` and either omit `store` or set it to `true`.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    response = client.responses.create(
        model=os.environ["OPENAI_TARGET"], input="Say hello", background=True
    )
    response = client.responses.retrieve(response.id)
    if response.status in ("queued", "in_progress"):
        response = client.responses.cancel(response.id)
    print(response.id, response.status)
```

Poll `GET /v1/responses/{response_id}` with the original token while the status is `queued` or `in_progress`. To stop work, send `POST /v1/responses/{response_id}/cancel`. A queued request becomes `cancelled` immediately. Running requests can remain `in_progress` until the worker stops. A late worker result cannot replace a cancellation. Repeating cancellation preserves an already finished result. Upstream usage may still be billed.

Background requests opt into [job storage](#background-inference). Successful results expire after one hour by default. Encrypted inputs and job metadata are retained for up to 24 hours after completion. Use the same response ID for `/input_items`. Delete a finished response to remove both encrypted payloads early. Deleting active work returns 409. Cancel it first.

### Stored responses

For foreground requests, storage is off by default. Send the JSON boolean `store: true` on `POST /v1/responses` to save the input items and final response envelope, including any metadata or instructions it contains. The gateway assigns a new `resp_…` ID and encrypts the result for 24 hours. For streaming requests, use the ID from the terminal `response.completed` or `response.incomplete` event. An interrupted stream leaves no retrievable partial response.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    saved = client.responses.create(
        model=os.environ["OPENAI_TARGET"], input="Say hello", store=True
    )
    print(client.responses.retrieve(saved.id).output_text)
    print(client.responses.input_items.list(saved.id, order="asc").data)
    client.responses.delete(saved.id)
```

`GET /v1/responses/{response_id}/input_items` lists the inputs as they were at generation time, including expanded conversation history. Later conversation edits do not change this snapshot. A string input becomes one user message. Results are newest first by default. Use `order=asc` for chronological order, `limit` (1–100, default 20) and `after` with the previous page’s `last_id`. Inline image URLs are saved but omitted from the list unless you request `include[]=message.input_image.image_url`. Other include options are unsupported. Responses saved before input capture return 404 on this route.

Use the same gateway token and unchanged project, permissions and workspace revision. Retrieval and deletion are local operations. Neither contacts the provider or repeats inference. Unknown, expired, deleted and inaccessible IDs return 404. Deletion removes the saved inputs and envelope and leaves usage accounting intact. Upstream IDs and replay of SSE events are unsupported.

### Continue a response

Pass a saved gateway response ID as `previous_response_id` on `POST /v1/responses`. Use the same workspace token. You can switch to another authorized Responses model or alias, including one on a different provider. The new provider receives the expanded history, including earlier input attachments. Use a destination approved for that data.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    first = client.responses.create(
        model=os.environ["OPENAI_TARGET"], input="Suggest a day trip from Lisbon.", store=True
    )
    follow_up = client.responses.create(
        model=os.environ["SECOND_TARGET"], previous_response_id=first.id,
        input="How can I get there by train?", store=True
    )
    print(follow_up.output_text)
```

The gateway prepends saved input items and the prior assistant’s text or function calls to the new input. It strips item IDs and skips private reasoning. Supply instructions and tool definitions again when needed. Each turn uses the selected model’s normal context and budget limits. Earlier tokens can be billed again. The same ID works on `POST /v1/responses/input_tokens` where input counting is supported.

Use either `conversation` or `previous_response_id` per request. Set `store: true` on each foreground turn you want to continue. For streaming, use the ID from the terminal response. For background jobs, wait for a successful result. Unfinished, failed and cancelled jobs return 409 when referenced. Deleted, expired or inaccessible records return 404. Each saved child has its own history snapshot, so deleting the parent does not erase the child or change a follow-up already queued.

### Count input tokens

Use a separate count request when you need to check prompt size before generation. Ordinary inference makes no extra count request. Use the same direct model ID, instructions, conversation, images and client tool definitions you plan to send. Leave out generation settings such as output limits, sampling controls and `stream`.

| Endpoint | Example response |
| --- | --- |
| [OpenAI](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count) `POST /v1/responses/input_tokens` | `{"object":"response.input_tokens","input_tokens":11}` |
| [Anthropic](https://platform.claude.com/docs/en/api/messages/count_tokens) `POST /v1/messages/count_tokens` | `{"input_tokens":7}` |

Using the clients and environment variables above, call the count method inside the corresponding client context.

```python
with OpenAI(base_url=origin + "/v1", api_key=token, max_retries=0) as client:
    count = client.responses.input_tokens.count(
        model=os.environ["OPENAI_TARGET"], input="hi"
    )
    print(count.input_tokens)

with Anthropic(base_url=origin, api_key=token, max_retries=0) as client:
    count = client.messages.count_tokens(
        model=os.environ["ANTHROPIC_TARGET"],
        messages=[{"role": "user", "content": "hi"}],
    )
    print(count.input_tokens)
```

The gateway sends the input to the selected provider. Each call uses a request slot and checks model access and concurrency. It generates no answer, consumes no generation token allowance and creates no spending reservation. A count cannot authorize a later request or override its budget checks. [Anthropic counts are estimates](https://platform.claude.com/docs/en/build-with-claude/token-counting), so actual billed usage can differ.

## Web search

Omit `web_search_options` for no search unless the alias enables it automatically. Send `"web_search_options": {}` to use the configured search provider on `POST /v1/chat/completions` or `POST /v1/jobs` (standard processing). For compatible OpenAI models on the official API endpoint, this sends the conversation to `/v1/responses` with the hosted `web_search` tool and `store: false`. The model can answer without a search. A positive `web_search_calls` counts completed search actions by unique ID. The response includes reported queries, cited URLs and Chat Completions citation annotations when available. The gateway omits search queries when `include_input` is false. Requests without web search keep their usual transport. Dedicated OpenAI search models such as `gpt-5-search-api` require provider search to be enabled for the request.

An alias pin takes priority. A nested alias inherits a shared pin when every branch specifies the same provider. Otherwise the router uses `API_SEARCH_PROVIDER` for unpinned aliases and direct models. It defaults to `provider` for the selected model’s own search. Set it to `searxng` with `SEARXNG_URL` configured to use gateway search. Branches with conflicting pins are excluded from search requests. To restrict a token to particular aliases, use the token’s alias allowlist.

Check `OPTIONS /v1/chat/completions?model=…` for `web_search_options` in the variant’s parameters. A variant listing `searxng` in `search_providers` uses SearXNG. The same body works with either provider.

```json
{
  "model": "research",
  "messages": [{"role": "user", "content": "What changed in the current release?"}],
  "web_search_options": {}
}
```

Only when SearXNG is selected by configuration can clients send `"web_search_options": {"provider": "searxng", "query": "Python release notes"}`. Attempts to select SearXNG on a provider-only route return HTTP 403 (`search_provider_disabled`). The optional `query` replaces the default query, which uses the first 512 characters of the latest user message after whitespace normalization. Explicit queries must contain 1–512 characters. Search engines receive the query. Earlier messages, attachment contents, system instructions and API credentials stay out of the search request. The model still receives its usual context. Supply a self-contained query for follow-ups that depend on earlier messages.

SearXNG works with text generation, including streaming and standard jobs. A successful search adds `web_search_provider`, `web_search_calls` and `web_search_details` to the response or final content chunk. Details include retrieval time in milliseconds, source titles and URLs, and the query unless `include_input` is false. This confirms retrieval of usable results. Check citations separately. Empty or unavailable results fail the request without retrying via provider search. Gateway search bypasses the model's hosted search tool and reserves room for the additional model input. It respects disabled web search, operation limits and the alias's completed-search requirement. Preflight never contacts SearXNG.

On aliases, `search_provider` can be `null` (gateway default for API calls, user choice in Playground), `provider` (provider only) or `searxng`. Set `require_search_query` to require a separate SearXNG query. When continuing a job that used an explicit query, include a fresh `search_query` alongside `content` in the follow-up body.

## Files and conversation history

Jobs and non-streaming Chat Completions share a request format. A prompt such as “make a video” alone can succeed with a text answer. Require a file explicitly. Check `OPTIONS /v1/chat/completions?model=...` using the selected token and the full target ID. Match all features on **one** variant. Use `POST /v1/chat/completions/validate` to check the actual payload before a paid call.

| Desired result | Request fields | Where to read it under `choices[0].message` |
| --- | --- | --- |
| Downloadable document | `"output_file":{"format":"pdf","filename":"brief.pdf"}` | `files[0].file.filename` and `files[0].file.file_data` (data URL) |
| Provider-generated image | `"modalities":["text","image"]` | `images[].image_url.url` (data URLs) |
| Provider-generated speech | `"modalities":["text","audio"],"audio":{"voice":"alloy","format":"wav"}` | `audio.data` (base64), `audio.format`, optional `audio.transcript` |
| Provider-generated footage | `"modalities":["video"]` | `videos[].video_url.url` (MP4 data URLs) |

Use one output at a time. A media modality can appear alone or with `text`. Omit `stream` for explicit file or media delivery. Image and video generation require a confirmed output capability. Input support alone is insufficient. If no compatible target remains, choose a different connection, alias. A provider returning plain text for an explicit media request fails with an error such as `image_output_missing`. A failed attempt can still consume quota.

### Document exports

The router can turn a text answer into PDF, DOCX, XLSX, CSV, TSV, TXT, Markdown or JSON. Set `output_file.format` to the lowercase extension. A document filename is optional and must use the same extension. For a spreadsheet, request a JSON array of records or a Markdown table. Plain prose can become a single column. Formulas in untrusted table strings stay inert. JSON export requires valid JSON.

### Native media

Request images, audio or video through `modalities`. The `output_file` field only supports documents and tables. Use the variant’s `input_modalities`, `output_modalities` and `audio_formats` for direct provider support. A voice ID must be valid for the selected model. The OpenRouter chat audio adapter assembles provider PCM16 chunks into a 24 kHz mono WAV. Other compatible chat providers may support MP3 or WAV.

### Image generation

Use `POST /v1/images/generations` for prompt-only requests across OpenAI Images, OpenAI Responses image tools, OpenRouter Images, Codex and compatible chat models with verified image output. The same routing, permission and budget checks apply to aliases and direct requests. Check `supported_endpoints` on `GET /v1/models/{id}?purpose=image` first. Models requiring a source or reference cannot generate from a prompt alone.

```python
import base64
from pathlib import Path

result = client.images.generate(
    model="studio/gpt-image-2.5-flare",  # Replace with your model or alias ID
    prompt="Draw a lakeside meadow at dawn.",
    output_format="jpeg",
)
Path("meadow.jpg").write_bytes(base64.b64decode(result.data[0].b64_json))
```

This endpoint supports a subset of [OpenAI Images](https://developers.openai.com/api/reference/resources/images/methods/generate/). Supply `model` and `prompt`. Optional `size` and `quality` must match the same variant or use `auto`. Only `n=1`, `stream=false`, `background="auto"` and `response_format="b64_json"` are supported. The response contains `created`, `output_format`, `data[0].b64_json` and token usage when reported. The gateway validates the original bytes without converting them or retrieving remote URLs.

Choose `output_format` from one variant’s `image_output_formats` with `image_min_inputs=0`. Omit it for automatic selection or when the list is empty. The same option is available as `image.output_format` in chat and jobs. Pixel-preserving edits require PNG.

- OpenAI Images supports `png`, `jpeg` and `webp`. [GPT Image 2.6](https://developers.openai.com/api/docs/guides/image-generation) also supports `gif` and `svg` through the direct Image API, subject to provider access.
- [OpenRouter Images](https://openrouter.ai/docs/guides/overview/multimodal/image-generation) uses the model’s advertised formats. Codex and generic chat paths return their native format without a format selector.
- The gateway accepts static SVG geometry and text with explicit dimensions or a viewBox. It rejects active content, stylesheets, embedded images and external links. GIFs are limited to 128 frames and 64 Mi pixels across frames.

### Image variations

Choose a model or alias with `/v1/images/variations` in `supported_endpoints` from `GET /v1/models/{id}?purpose=image`. Upload one still PNG, JPEG or WebP image up to 5 MiB.

```sh
curl "$GATEWAY_ORIGIN/v1/images/variations" \
  -H "Authorization: Bearer $API_TOKEN" \
  -F "model=$IMAGE_TARGET" -F "image=@source.png" \
  -F "response_format=b64_json"
```

For JSON, send `model` and an `images` array containing one `{"image_url":"data:image/png;base64,…"}` object. The result contains one base64 image in `data[0].b64_json`. Use the target’s supported edit sizes, qualities and output formats. Use `/v1/images/edits` for a custom prompt, references or a mask.

[OpenAI retired the native variations endpoint](https://developers.openai.com/api/reference/resources/images/methods/create_variation). The gateway uses the selected provider’s image editing workflow and standard edit pricing. It asks the model to vary lighting, textures and fine details while keeping the subject, style and lettering recognizable. Results depend on the model.

### Image edits

Use `POST /v1/images/edits` with a direct model or alias that advertises this endpoint in `GET /v1/models/{id}?purpose=image`. Check `image_editing`, `image_references`, `image_mask` and input counts on the same capability variant. The first image is the source. Later images are ordered references. A mask applies to the source only.

```python
with open("poster.png", "rb") as source:
    result = client.images.edit(
        model="studio/gpt-image-2.5-flare",
        prompt="Change the background to light blue.",
        image=source,
    )
```

The [OpenAI edit request](https://developers.openai.com/api/reference/resources/images/methods/edit/) can use multipart form fields `model`, `prompt`, one or more `image` or `image[]` uploads and an optional `mask` upload. For JSON, use inline data URLs in `images` and optionally `mask`. The gateway does not fetch remote URLs or resolve provider file IDs.

```json
{
  "model": "studio/gpt-image-2.5-flare",
  "prompt": "Change the background to light blue.",
  "images": [{"image_url": "data:image/png;base64,<poster>"}],
  "mask": {"image_url": "data:image/png;base64,<mask>"}
}
```

The same single-image options and base64 response as generation apply. Use chat or jobs for reference-only generation, exact pixel preservation, aspect ratios or queued delivery.

#### Check image support

Use `GET /v1/models?purpose=image` with the calling token. To list a particular account, set `X-AI-Provider` to its name. Inspect `OPTIONS /v1/chat/completions?model=...`. Match every requested feature on **one variant** with `image` in `output_modalities`.

| Check | Variant fields |
| --- | --- |
| Edit the first image, use references or apply a mask | `image_editing`, `image_references`, `image_mask` |
| Preserve pixels outside a same-size masked edit | `image_preserve_unmasked` |
| Set a size **or** a ratio, plus optional quality | `image_sizes`, `image_aspect_ratios`, `image_qualities` |
| Number of inputs, including the source and excluding the mask | `image_min_inputs`, `image_max_inputs` |
| Smallest allowed edge and maximum pixel area per image | `image_min_edge`, `image_max_pixels` |

Connection and model permissions, all aliases on the selected path all apply. The permissions are `image_generation` for all image output, `image_editing`, `image_references` and `image_mask`. Masks require source editing. Omit optional settings to use provider defaults. If no model can serve the combination, the router rejects it without dropping references, the mask or the requested size.

Send this body to `POST /v1/jobs` or `POST /v1/chat/completions`, replacing the target with one listed for your token. To check the request without generating an image, first send it to `POST /v1/chat/completions/validate`.

```json
{
  "model": "studio/gpt-image-2.5-flare",
  "messages": [{"role": "user", "content": "Draw a landscape of a lakeside meadow at dawn."}],
  "modalities": ["image"],
  "image": {"size": "1536x864", "quality": "low"}
}
```

#### Source images, references and masks

Send one user message with the instruction as text. Use inline data URLs in `image_url` parts or [named file parts](#files-and-conversation-history). Replace each placeholder below with the raw base64 of that file. This example uses a 1536 × 864 source and mask.

```json
{
  "model": "studio/gpt-image-2.5-flare",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "Replace the badge with the logo in reference 1. Use reference 2 for color. Preserve the poster text and layout."},
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,<poster>"}},
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,<logo>"}},
      {"type": "image_url", "image_url": {"url": "data:image/png;base64,<palette>"}}
    ]
  }],
  "modalities": ["image"],
  "image": {
    "action": "edit",
    "mask": "data:image/png;base64,<mask>",
    "preserve_unmasked": true,
    "size": "1536x864",
    "quality": "low"
  }
}
```

- With images, `action` defaults to `edit`. The first image is the source. Remaining images are visual references in order. With `action: "generate"`, **all** images are references for a new composition. Omit the mask and pixel protection in that case. Without images the default is generation.
- Upload still PNG, JPEG or WebP images, at most 33,554,432 pixels each. At most six files and 5 MiB of decoded input are shared across source, references and mask. An edit with a mask therefore allows up to four references. No remote URLs, paths, animations or mixed document inputs are accepted for these edits.
- A mask requires a PNG source and a matching PNG with an alpha channel. Transparent pixels indicate the edit area. Provide at least one fully transparent pixel. [A provider mask guides the model](https://developers.openai.com/api/docs/guides/image-generation#edit-an-image-using-a-mask) and may leave changes elsewhere.
- `preserve_unmasked` defaults to false. When true, use upright 8-bit PNGs and a supported source size. The router requests that size automatically and rejects an explicit mismatch. It uses the provider edit under fully transparent mask pixels, copies the original under opaque pixels and blends partially transparent edges. For opaque sources it requests opaque output. If the model still returns transparency and the protected edge is one solid color, that color backs the edit so the previous object cannot show through. Otherwise provider transparency is retained. Review the boundary and the fidelity of any generated logo.
- For an aspect-ratio model use e.g. `"image": {"action": "edit", "aspect_ratio": "16:9"}` instead of an exact size. The provider picks the dimensions. The router allows up to 5% deviation for pixel-grid rounding.

#### Provider behavior and delivery

| Variant | Delivery |
| --- | --- |
| `openai_images` | A listed GPT Image 2, Flare or Sunburst model on the official OpenAI API key connection uses [generations](https://developers.openai.com/api/reference/resources/images/methods/generate) for prompts and [edits](https://developers.openai.com/api/reference/resources/images/methods/edit) with ordered inline images for edits and reference-guided generation. The mask is separate. |
| `openai_responses_image` | GPT-6.3 Astra on the OpenAI API key connection uses one hosted [image tool](https://developers.openai.com/api/docs/guides/tools-image-generation) call, ordered `input_image` parts and optional `input_image_mask`. The provider selects the underlying generator. Ordinary Astra chat still uses Chat Completions. |
| `openrouter_images` | The official [OpenRouter Images API](https://openrouter.ai/docs/guides/overview/multimodal/image-generation) advertises output formats, ratios and reference limits in `/images/models`. Inputs become ordered `input_references`. The router requires an inline result. This adapter has no edit mask and cannot guarantee token usage reporting. |
| Compatible chat or [Codex](#generated-images) | A target must support both image input and output for edits or references. Ordered images travel with the instruction. Masks, size and quality controls require a variant that explicitly supports them. |

For the three dedicated image adapters, use one user prompt, including any image parts. The total instruction limit is 32,000 characters including role guidance. Omit prior turns, sampling, reasoning, search and structured-output settings. Use an alias without a required text schema, field checks or an evaluator. Only the Responses adapter supports an optional `max_completion_tokens` here. A request with `["text","image"]` is also accepted.

Read the inline result at `choices[0].message.images[0].image_url.url`. Assistant `content` can be null. The router verifies image bytes and requested dimensions before delivery. It never downloads provider-supplied image URLs. Visible input history includes filenames, sizes and `purpose` (`source`, `reference` or `mask`) without file bytes. A mask also records `preserve_unmasked`. Set `include_input: false` to omit that history. Jobs store inputs encrypted for restart under the usual retention rules.

To edit the result, start a new job with its inline image as the first input, or choose **Edit image** beside the download. Add any references and mask again. A text-only `/continue` request after a reference or source edit returns `image_edit_requires_new_job` to avoid resending the previous source.

Use `POST /v1/chat/completions/validate` to check the image request with its files before sending it for inference. Live evaluation checks image delivery, and visual correctness needs separate review. A failed call or a restart can incur charges. Reported tokens alone do not establish the total price. Inspect the trace before retrying.

### Video generation

Choose a model or alias from `GET /v1/models?purpose=video`. Check its detail endpoint with the same purpose for `supported_endpoints`, `video_backend`, `video_aspect_ratios` and `video_durations`. Choose settings supported together by one variant.

#### Asynchronous video API

Send JSON or multipart text fields with the same gateway token throughout. Replace the model below with a permitted target. OpenRouter uses its video models and direct OpenAI accounts use hosted animation.

```sh
curl -i "$BASE_URL/v1/videos" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"model":"studio/gpt-6.3-astra","prompt":"Animate a bouncing ball","seconds":"4","aspect_ratio":"16:9"}'
```

Only `model` and `prompt` are required. Use `seconds` or `duration` for whole seconds. Use `aspect_ratio` or `size` for framing. **Size only selects an aspect ratio.** For example, `1280x720` selects `16:9` and the backend determines the resolution. Reference uploads and thumbnail variants are unsupported.

- A queued request returns HTTP 202. Poll the `Location` URL (`GET /v1/videos/{video_id}`) until the status changes from `queued` or `in_progress`. Check `error` on failure. Progress is 100 on completion and 0 otherwise.
- For `completed`, download `GET /v1/videos/{video_id}/content` before `expires_at`. The response is binary MP4. Pending downloads return 409 and expired results return 410 while retained.
- `GET /v1/videos` lists this token’s explicit video jobs created since migration 045, including those submitted through Jobs. Use `limit` (1–100, default 50), `order` (`desc` by default or `asc`) and `after` (previous page’s `last_id`).
- `DELETE /v1/videos/{video_id}` requests cancellation or erases a completed result from the shared job. A running cancellation can return 202. Provider charges may still apply.

#### Chat Completions and Jobs

Use one user prompt. Omit prior turns, web search, streaming, sampling and reasoning options. Require `"modalities":["video"]` explicitly. The API never starts a hosted container based on prompt wording. The Jobs form can suggest video or ask you to choose an output.

New direct OpenAI API key and OpenRouter accounts enable video by default. Existing accounts keep their settings. For a direct OpenAI API key, check **Enable OpenAI-hosted video** on the account and refresh after changes. A supported model can offer several variants on the same ID. Look for `video_backend: "openai_hosted"` and `video` in that variant’s `output_modalities`. Ordinary chat still uses the chat endpoint. The example assumes a connection named `studio`. Substitute an ID returned for your token.

```json
{
  "model": "studio/gpt-6.3-astra",
  "messages": [{"role": "user", "content": "Animate a comet arcing over a moonlit lake with a fading trail and reflections."}],
  "modalities": ["video"],
  "video": {"aspect_ratio": "16:9", "duration": 3},
  "max_completion_tokens": 4096
}
```

The router submits one [Responses API hosted shell](https://developers.openai.com/api/docs/guides/tools-shell) request with `store: false` in a new 1 GB container with outbound networking disabled. The animation runs at OpenAI. The router retrieves the generated file from that container, checks the H.264 track, dimensions and requested duration, and requests container deletion on completion, cancellation or failure. Idle containers expire after 20 minutes. Text alone cannot satisfy a video request. A missing, oversized or mismatched file fails the job.

OpenAI reports token counts in `usage`. The token budget covers reported tokens. [Container usage is billed separately](https://developers.openai.com/api/docs/pricing#built-in-tools). Reasoning and code generation share the output token limit. Jobs shows the lower of the project and alias ceilings. Use a short scene and include all necessary details in the prompt. The container cannot inspect a website. Use a dedicated video provider for photographic footage.

If OpenAI hits the token limit while writing its final message, the router checks for a finished MP4 only after a successful shell command. The same file validation applies. Refusals and content filtering stop delivery. A missing result at the token limit returns `hosted_video_token_limit`. The adapter never submits another render automatically. Check the trace before restarting a paid job.

For the [OpenRouter video API](https://openrouter.ai/docs/guides/overview/multimodal/video-generation), check **Enable text-to-video models** on the account and refresh the catalog after changes. The variant shows `video_backend: "openrouter"`.

```json
{
  "model": "studio/google/veo-3.1-fast",
  "messages": [{"role": "user", "content": "A raindrop lands on a lake at dawn. Follow the expanding ripples."}],
  "modalities": ["video"],
  "video": {"aspect_ratio": "9:16", "duration": 4}
}
```

Omit `video` to use the provider’s defaults. Optional `aspect_ratio` and `duration` (seconds) must appear in `video_aspect_ratios` and `video_durations` on one variant from `OPTIONS /v1/chat/completions?model=...`. A chat provider advertising video with no such controls accepts only the modality. `output_file.format` does not accept MP4. Reuse a saved prompt and select an authorized video target to request a new clip.

OpenRouter video jobs incur media charges and cannot satisfy token usage budgets. Neither video integration can enforce a token-based dollar ceiling. Both have a 15-minute execution timeout and accept MP4s up to 12 MiB. The router polls OpenRouter and fetches the first output through the same authenticated API. The provider may continue processing and charging after cancellation or disconnection. Check provider history before resubmitting.

### Attachments

Send a JSON array of content parts on a `user` message. Supply the whole file inline. External URLs, server paths and provider file IDs are unsupported. The small example contains a two-column CSV.

```json
{
  "model": "reports",
  "messages": [{
    "role": "user",
    "content": [
      {"type": "text", "text": "Summarize the attached values."},
      {"type": "file", "file": {"filename": "sample.csv", "file_data": "bmFtZSx2YWx1ZQpBLDEK"}}
    ]
  }],
  "output_file": {"format": "docx"}
}
```

* `file_data` takes standard base64 or a base64 data URL with a matching media type. Give the file a simple name of up to 120 characters.
* Document text and visible worksheet values are extracted locally. Encrypted or textless PDFs, scanned pages without text, legacy Office binaries, macros and embedded objects are unsupported. There is no OCR. The router treats the extracted reference as untrusted user data.
* PNG, JPEG, GIF, WebP, WAV, MP3 and MP4 use native media inputs. The chat part forms `image_url`, `video_url` (data URLs only) and `input_audio` (base64 `data` and `format`) also work. Select a model accepting **every** input type. Video input and video generation are separate capabilities.
* Send up to 6 files per conversation, 5 MiB combined before base64, 32 parts per user message, 512 KiB of extracted document text and 8 MiB for the whole JSON request. The 1 MiB text limit excludes encoded attachment bytes. PDF processing stops at 100 pages. Workbook bounds include 32 sheets, 10,000 rows per sheet, 200 columns and 50,000 cells overall.
* Native media pricing may depend on pixels or duration. The router uses a context estimate and cannot certify a token-based cost ceiling for unpriced media. Keep sensitive attachments on connections authorized to process them.

### Playback and follow-ups

Successful non-streaming responses normally include `input_messages` in order. Each item has a user or assistant `role`, `content` and an optional `name`. Attachments appear as `attachments` with `filename`, `mime_type` and `bytes`. Append the current `choices[0].message` for playback. The response excludes system and developer messages and raw input files. This projection is for display. A model can still quote material from its input in the answer. Treat the response as sensitive and scrub application logs.

Set `"include_input":false` to suppress this projection. SSE streams, job listings, submission receipts, status events, errors and traces omit the conversation. Job results with retained input also include `job_id` and `requested_output` (`auto` if unspecified). Historical jobs without saved inputs can only return their saved answer.

Send `POST /v1/jobs/{id}/continue` with `{"content":"Shorten the second paragraph."}` under the original authorization and a fresh idempotency key. The router creates a **new job** with the original messages, files and settings, followed by the last assistant text or audio transcript and the new user turn. The original result must still be available. Image-only and video-only answers without text have no assistant turn to continue. All limits and permissions are rechecked. Each child job retains its own encrypted copy of the conversation. Erasing a parent result leaves those copies and the parent's encrypted restart input under their own retention rules.

In the signed-in workspace, **Continue in Playground** copies the visible user and assistant text into a draft. **Reuse prompt** uses just the latest user text. Neither action copies hidden instructions or the original input files. Review the target, token and output format, and reattach any files you need. Sending saves an independent [Playground conversation](../README.md#playground) until deleted. **Restart job** replays the saved request as a background job. Both live and queued requests can incur provider charges.

## Message Batches

Submit up to 100 non-streaming Messages requests in one JSON body (8 MiB maximum). Replace `connection/model` with an authorized chat model or workspace alias. Each item can use a different route. The gateway runs jobs through its own queue at normal provider rates. No provider batch discount applies automatically.

```sh
curl "$GATEWAY_ORIGIN/v1/messages/batches" \
  -H "x-api-key: $API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"requests":[{"custom_id":"first","params":{"model":"connection/model","max_tokens":64,"messages":[{"role":"user","content":"Hi"}]}}]}'
```

Give each request a unique `custom_id` of 1–64 ASCII letters, digits, underscores or hyphens. Supply `model`, a positive integer `max_tokens` and user or assistant `messages`. Use text or inline base64 images on compatible models. Optional fields are `system`, `temperature`, `top_p`, `stop_sequences` and `stream: false`. Unsupported fields such as tools or thinking cause the entire submission to fail validation.

Use the same workspace token for all operations. Poll the returned `Location` until `processing_status` is `ended`, then fetch the relative `results_url` from the gateway. Match each JSONL record by `custom_id` and inspect `result.type` for `succeeded`, `errored`, `expired` or `canceled`. Download results promptly because the gateway's job result retention applies.

| Method and path | Behavior |
| --- | --- |
| `GET /v1/messages/batches` | List batches with optional `limit` (1–100, default 20) and either `after_id` or `before_id` |
| `GET /v1/messages/batches/{id}` | Retrieve status and request counts |
| `POST /v1/messages/batches/{id}/cancel` | Request cancellation of unfinished jobs and keep completed results |
| `GET /v1/messages/batches/{id}/results` | Stream JSONL once processing ends, otherwise return 409 |
| `DELETE /v1/messages/batches/{id}` | Remove an ended batch and its payloads while preserving accounting records, otherwise return 409 for active work |

## Multipart batch uploads

Use the [Uploads API](https://developers.openai.com/api/reference/resources/uploads/methods/create) to send a JSONL batch in chunks. The gateway stores encrypted parts locally for up to one hour. Each workspace can have 20 pending uploads. The final file must fit the gateway batch limits of 8 MiB and 100 JSONL records. Split files near 8 MiB into smaller parts to leave space for multipart headers.

| Operation | Request |
| --- | --- |
| `POST /v1/uploads` | Send JSON with `purpose: "batch"`, a `.jsonl` filename, `mime_type` such as `application/jsonl`, and the exact total `bytes`. |
| `POST /v1/uploads/{id}/parts` | Send a multipart file named `data`. Save the returned part ID. Up to 100 nonempty parts per upload. |
| `POST /v1/uploads/{id}/complete` | Send all `part_ids` once each in file order and optionally the hex `md5` checksum. |
| `POST /v1/uploads/{id}/cancel` | Discard the pending upload and its parts. |

Use the same gateway token throughout. Completion returns a file with the same 24-hour lifetime and normalized filename (`batch.jsonl`) as a direct file upload. Custom file expiry and other file purposes are unsupported. Each line can target a different authorized chat model or alias. Inference starts only after you submit the file to [bulk inference](#bulk-inference).

```python
from pathlib import Path

path = Path("requests.jsonl")
upload = client.uploads.create(
    filename=path.name, bytes=path.stat().st_size,
    mime_type="application/jsonl", purpose="batch",
)
with path.open("rb") as source:
    parts = [
        client.uploads.parts.create(upload.id, data=chunk).id
        for chunk in iter(lambda: source.read(1024 * 1024), b"")
    ]
completed = client.uploads.complete(upload.id, part_ids=parts)
print(completed.file.id)
```

## Bulk inference

Send up to 100 non-streaming Chat Completions requests in one submission. Each item may select a different authorized provider model or workspace alias. The gateway checks all request shapes, routing grants and queue capacity before committing the batch. Workers check live model availability and enforce normal limits, budgets and authorization for each job. One failed job does not cancel its siblings.

```sh
curl "$GATEWAY_ORIGIN/v1/batches" \
  -H "Authorization: Bearer $API_TOKEN" \
  -H "Idempotency-Key: report-42" \
  -H "Content-Type: application/json" \
  -d '{"requests":[
    {"custom_id":"summary","body":{"model":"writer","messages":[{"role":"user","content":"Summarize the benefits of caching."}]}},
    {"custom_id":"review","body":{"model":"research","messages":[{"role":"user","content":"List common cache invalidation errors."}]}}
  ]}'
```

Replace the example aliases with targets visible to your token. Use a stable idempotency key for retries. Reusing it with different items during retention returns 409. Each `custom_id` must be unique within the submission and contain 1–128 printable characters. The 8 MiB submission limit includes multipart overhead. Individual job limits still apply. Input history is omitted from results unless you set `include_input: true` in the item body.

For the [OpenAI Batch](https://developers.openai.com/api/docs/guides/batch) file workflow, upload a multipart `file` with `purpose=batch` to `POST /v1/files`. Each JSONL line uses the item format above with `"method":"POST"` and `"url":"/v1/chat/completions"`. Submit the following JSON with the uploaded file's ID.

```json
{"input_file_id":"file-…","endpoint":"/v1/chat/completions","completion_window":"24h"}
```

**Processing and cost.** Both formats default to standard gateway jobs at normal provider rates. The accepted `24h` field is for client compatibility. The configured queue and result lifetimes apply. For eligible OpenAI requests only, send `X-AI-Processing: batch` to opt into the discounted processing described below. An incompatible item rejects the entire submission.

| Request | Result |
| --- | --- |
| `GET /v1/batches` | Latest 20 visible groups |
| `GET /v1/batches/{id}` | Status, request counts, item IDs, job IDs and available result file IDs |
| `POST /v1/batches/{id}/cancel` | Cancel pending work and preserve completed results |
| `GET /v1/files` | List unexpired batch inputs visible to this token. Optional filters are `purpose=batch`, `order` (`asc` or `desc`, newest first by default), `limit` (1–10,000, default 50) and `after` (previous page’s `last_id`). |
| `GET /v1/files/{file_id}` | Retrieve an uploaded input’s metadata, including byte count and expiry. Generated output and error IDs are available on the batch and support content downloads only. |
| `GET /v1/files/{file_id}/content` | Download an input, successful output or error file as JSONL |
| `DELETE /v1/files/{file_id}` | Delete an uploaded input without changing submitted jobs |

Poll the returned `Location` while the status is `in_progress` or `cancelling`. Check both `output_file_id` and `error_file_id` when processing ends. Match results by `custom_id`. Individual results are also available via `GET /v1/jobs/{job_id}/result` as each job finishes. Results expire independently, by default one hour after each job finishes. Download early results promptly for long-running batches.

Files and batch membership are encrypted and scoped to the submitting token and workspace revision. Inputs expire after 24 hours, with at most 20 unexpired uploads per workspace. Batch history follows the underlying jobs. Changing the workspace revision or rotating the token invalidates access.

## Background inference

Use `POST /v1/jobs` for work that must continue after the submitting connection closes. Send the same JSON as Chat Completions, with streaming omitted or false. The router checks the request shape, target and grants at submission. Model discovery, capability checks, budgets, validation and provider calls run at execution time. A 202 acknowledges a durable submission. The eventual answer can still fail validation.

**Discounted processing.** Add `X-AI-Processing: batch` to a new job to opt in. New submissions default to `standard`. Batch job metadata includes `"processing": "batch"`. Restarts and follow-ups inherit the mode. Set the header to `standard` or `batch` to change it on the new job. Use a fresh idempotency key when changing mode.

```http
POST /v1/jobs HTTP/1.1
Authorization: Bearer <token>
Content-Type: application/json
Idempotency-Key: summary-2026-12-21
X-AI-Processing: batch

{"model":"openai/gpt-4o-mini","messages":[{"role":"user","content":"Summarize these meeting notes..."}]}
```

Replace `openai` with your OpenAI API connection name. Choose a Batch-capable Chat Completions model or an alias with an eligible target. Only text requests without search, classifiers or evaluators qualify. Ineligible targets cannot fall back to standard processing. The provider validates model support at submission. Cost estimates use explicit Batch rates from pricing snapshots. Missing rates can prevent cost-based routing or admission under a budget.

Each provider attempt uploads a separate JSONL file to [OpenAI Batch](https://developers.openai.com/api/docs/guides/batch). Allow up to 24 hours after provider submission, plus local queue and transfer time. Explicit deadlines still apply. Batch jobs have separate worker slots but hold shared project, provider and token reservations. With a usage-limited token, subsequent jobs can reach their queue deadline while waiting.

The gateway sets a 25-hour expiry for provider input and output files, requests file deletion after processing and attempts cancellation on interruption. If the router stops or loses the submission response, a remote job or file can remain. The router cannot resume that remote job after a crash. Check the provider before restarting because completed work can still be billed.

| Operation | Result |
| --- | --- |
| `OPTIONS /v1/jobs` | Input and file limits, restart and follow-up support, queue lifetime, result lifetime and retention in seconds |
| `POST /v1/jobs` | Job metadata and a relative `Location`. A pending job returns 202. Replaying a finished submission returns 200. |
| `POST /v1/jobs/{id}/restart` | Submit a finished job’s saved input as a new job. Returns its metadata and relative `Location`. |
| `POST /v1/jobs/{id}/continue` | [Append a user turn](#playback-and-follow-ups) to a successful job and submit the conversation as a new job. |
| `GET /v1/jobs` | Newest 50 jobs visible to this token |
| `GET /v1/jobs/{id}` | Current status, Unix timestamps, trace ID once admitted and any controlled error code |
| `GET /v1/jobs/{id}/events` | SSE `status` events with the latest metadata. Reconnecting gives the current state. Fast transitions can be coalesced. No generated tokens appear here. |
| `GET /v1/jobs/{id}/result` | Chat Completions JSON with the available visible turns and a trace header on success. A pending job returns 409 with `Retry-After`. An expired result returns 410. Failed jobs expose the controlled error. |
| `DELETE /v1/jobs/{id}` | Cancel a queued job, request interruption of a running job, or erase a successful result early. Retains the duplicate marker and metadata. |

Save a distinct `Idempotency-Key` **before** submission. Use the same key, token, body and router headers to recover a lost submission response. A changed request under the same key returns 409 `idempotency_conflict`. Without a key, each submission creates a new job. Queued and live calls share admission duplicate protection. Avoid submitting the same work through both interfaces.

```python
import asyncio
import os

import httpx


async def run_job(payload, saved_key):
    headers = {"Authorization": "Bearer " + os.environ["API_TOKEN"]}
    async with httpx.AsyncClient(
        base_url=os.environ["AI_BASE_URL"].rstrip("/") + "/",  # Include /v1
        headers=headers, timeout=30,
    ) as api:
        submitted = await api.post(
            "jobs", json=payload,
            headers={"Idempotency-Key": saved_key, "X-AI-Trace": "true"},
        )
        submitted.raise_for_status()
        job = submitted.json()
        path = "jobs/" + job["id"]
        while job["status"] in {"queued", "running", "cancelling"}:
            await asyncio.sleep(2)
            current = await api.get(path)
            current.raise_for_status()
            job = current.json()
        if job["status"] != "succeeded":
            raise RuntimeError(job["status"], job.get("error"), job.get("trace_id"))
        result = await api.get(path + "/result")
        result.raise_for_status()
        return result.headers["X-AI-Trace-ID"], result.json()
```

Every job belongs to the authenticated workspace. The signed-in owner can use **Jobs** to read retained results, cancel pending work and erase results across all tokens in that workspace. The detail page displays successful results automatically. The jobs list fetches metadata only. The owner can restart a finished job using an active workspace token. The original token is selected by default when available. Revoking a token cancels outstanding work under that credential. Previously completed results remain available to the workspace until expiry or erasure.

**Manual restart.** Send an empty POST to the job’s `/restart` path. Use a new `Idempotency-Key` for each intentional run and reuse it to recover a lost response. The saved request includes the target, messages and supported router headers. The endpoint rejects a body or overrides to those headers except for `X-AI-Processing`. A new job has a fresh queue deadline and uses the current routing configuration, access rules, budgets and rate limits. Its execution can incur another charge. The original job, result and trace remain unchanged.

Restart is available for `succeeded`, `failed`, `cancelled`, `interrupted` and `expired` jobs within history. A `queued`, `running` or `cancelling` job returns 409 `job_active`. Wait for the worker to finish stopping before restarting. If the previous worker discarded the input before migration 018, restart returns 410 `job_input_unavailable`. Submit the request again through `POST /v1/jobs`. A missing or inaccessible job returns 404 `job_not_found`.

For clients using `/v1/jobs`, the submitting token, its grants and workspace revision define visibility. A different token, a rotated credential or a revised workspace cannot use a job ID to fetch an earlier result or restart that job. The worker reauthorizes before dispatch and publication. Job metadata, status events and logs exclude messages, answers and bearer tokens.

An idle worker claims a job from PostgreSQL. A token with a usage budget can have only one outstanding charge. Its jobs wait while a live request holds that reservation, and workers can serve other tokens. An internal retry after a capacity rejection **before admission** keeps the original queue deadline and releases its temporary project rate reservation. Once admitted, the queue never retries a paid operation. Standard jobs use the selected alias’s failover and validation policies inside that execution. A dispatched Batch request never fails over to another provider or to standard pricing.

`cancelled` stops local delivery and requests upstream cancellation when possible. `interrupted` means the worker could not establish a final result. Reconcile the trace and possible usage before deciding whether to submit new work. A full workspace queue returns 429 `job_queue_full`.

Submitting a job opts into temporary storage of encrypted content. A job’s encrypted input and metadata are retained until 24 hours after the job finishes. Successful results expire after one hour by default. Erasing a result removes the saved answer immediately and leaves the encrypted input available for restart. While a result is available the API returns the [visible conversation](#playback-and-follow-ups) by default. The raw encrypted request is never downloadable. Physical cleanup runs periodically while the services are available. Backups can retain ciphertext longer. See [deployment settings](../README.md#background-inference).

## An example client

Use a job ID created and saved **before** calling the router. Reuse it across worker restarts. The example targets an alias chosen by the operator and asks for a small structured result. The caller supplies the acceptance function and handles its own job state.

```python
import os
import httpx
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict

class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str

async def classify(job_id, text, accept):
    base = os.environ["AI_BASE_URL"].rstrip("/")  # Include /v1
    token = os.environ["API_TOKEN"]
    model = os.environ["AI_ALIAS"]  # e.g. classify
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
    async with httpx.AsyncClient(base_url=base, headers=headers, timeout=30) as api:
        options = await api.options("chat/completions", params={"model": model})
        options.raise_for_status()
        preview = await api.post("chat/completions/validate",
                           json={**payload, "validation_schema": schema})
        preview.raise_for_status()
        if not preview.json()["valid"]:
            raise ValueError(preview.json()["error"])
        async with AsyncOpenAI(api_key=token, base_url=base, max_retries=0, timeout=120) as client:
            reply = await client.chat.completions.create(
                **payload, extra_body={"validation_schema": schema},
                extra_headers={"Idempotency-Key": job_id, "X-AI-Trace": "true"},
            )
        trace = reply.routing
        if trace["requested"] != model or trace["outcome"] != "completed":
            raise RuntimeError("Unexpected alias or outcome")
        choice, = reply.choices
        if choice.finish_reason != "stop" or choice.message.refusal:
            raise RuntimeError("Incomplete response")
        result = Answer.model_validate_json(choice.message.content)
        return trace["trace_id"], reply.model, result, accept(text, result)
```

Persist the outcome before acknowledging the job. Submit feedback independently with the returned trace ID. A failed feedback request must never trigger regeneration. In a high-volume client, reuse connections and run discovery during integration or configuration changes. Only run per-request preflight when it adds useful information.

## Response and prompt caching

Use the [Caching page](../README.md#response-and-prompt-caching) to enable **Exact responses** for an alias. To check reuse with the same API token, send two identical text requests to the same router. Replace `summarize` with the configured alias.

```bash
for attempt in 1 2; do
  curl -sS -D - -o /dev/null "$GATEWAY_URL/v1/chat/completions" \
    -H "Authorization: Bearer $API_KEY" \
    -H "Content-Type: application/json" \
    -d '{"model":"summarize","messages":[{"role":"user","content":"Summarize this in five words. The library opens at noon on Saturday."}]}' |
    grep -iE '^x-ai-(trace-id|cache-)'
done
```

An eligible first call normally returns `MISS` and the second `HIT`. Each call has its own trace. Use a distinct `Idempotency-Key` per request if sending one. Reusing an idempotency key still invokes duplicate-request handling.

| Request header | Effect |
| --- | --- |
| `X-AI-Cache: bypass` | Skip response lookup, sharing and writes for this call. Also bypass the separate classification cache. |
| `Cache-Control: no-store` or `no-cache` | Bypass gateway response reuse, even when refresh was requested. |
| `X-AI-Cache: refresh` | Request a new answer. Concurrent refreshes can share one generation. Only a successful, eligible replacement can take the place of the stored answer. |
| `X-AI-Cache-TTL: 60` | Cap the lifetime for this request. Values must be whole seconds from 1 to 86,400. Repeat with the same cap to match. |
| `X-AI-Prompt-Cache: bypass` | Omit gateway prompt caching hints for this call. The provider may perform automatic prefix reuse. |

These headers cannot enable a disabled policy or extend the configured lifetime. Duplicate or unsupported `X-AI-Cache`, `X-AI-Cache-TTL` and `X-AI-Prompt-Cache` values return HTTP 400. The router's outgoing `Cache-Control: no-store` keeps HTTP intermediaries from storing responses.

| `X-AI-Cache-Status` | Meaning |
| --- | --- |
| `MISS` | No usable stored answer. A successful call can populate the cache. |
| `HIT` | Replayed a completed answer. `X-AI-Cache-Age` and `X-AI-Cache-TTL` report age and remaining lifetime in seconds. |
| `COALESCED` | Joined a matching in-flight call. No additional answer generation was required. |
| `REFRESH` | Started a fresh generation for a refresh request. |
| `BYPASS` | Reuse was disabled, ineligible or explicitly bypassed. Includes the initial live call in **Deduplicate only** mode. |

A miss or refresh describes the decision made before delivery. Check **Caching → connection → Cached responses** to verify storage. Only the signed-in workspace owner can inspect the table and open an individual answer while it remains available. Opening the answer leaves hit counts and expiry unchanged. Traces contain cache decisions without prompts or answer text.

### What can match

Each step depends on its actual inputs. Keep the target, messages in order, generation settings, schema property order and streaming options stable. Reordering ordinary JSON object keys is safe. Changing prior messages changes a context-dependent step. Workspace, token, project, API or Playground origin, session, routing and policy boundaries also apply. Keep `X-AI-Session` stable within a session. A new Playground chat has its own partition.

The gateway can replay eligible live text chat, including checked JSON and complete SSE streams. Messages can be plain strings or supported lists of text parts. Part boundaries and order affect the key. It skips jobs, batches, benchmarks, active classification or evaluation, search, attachments, media and file output. It never stores partial, rejected, truncated, oversized or fallback responses. **Deduplicate only** retains no completed entries. In-memory entries and live coordination belong to a single router and disappear on restart.

Every request still passes authorization, policy, admission and idempotency checks. A hit or coalesced answer reports zero new billable usage. Rejected feedback on a source or replay invalidates that generation. A clear or policy change during a fill can return HTTP 409 with `cache_fill_invalidated` to a waiter. Review the request before starting another paid generation.

Provider prompt caching is independent. Stable instructions at the start of a request may reduce input processing even when later text changes. The provider still generates the answer and reports usage where supported. Hints cannot guarantee a prefix hit. Paid prefix writes require explicit permission on a supported, priced route.

## Conversation affinity

Send `X-AI-Session` with a published alias to keep subsequent calls on a successful fallback. Reuse the session value across turns. Use a different `Idempotency-Key` for each new generation. For example, a second turn might send

```bash
curl -sS "$GATEWAY_URL/v1/chat/completions" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -H "X-AI-Session: chat-482" \
  -H "Idempotency-Key: chat-482-turn-2" \
  -d '{"model":"research","messages":[{"role":"user","content":"Which tests failed?"},{"role":"assistant","content":"The login test failed."},{"role":"user","content":"How can I reproduce it?"}]}'
```

* Use one opaque, printable ASCII value of 1–128 characters without surrounding spaces. Omit the header to let the strategy choose independently each turn. The gateway keeps the session ID out of provider headers and traces.
* The pin controls routing only. Include the complete conversation in `messages`. Playground and standard job continuations supply a session automatically.
* Pins are scoped to the credential, permissions, workspace revision, alias, task and rollout variant. They expire after six idle hours. A changed policy or an ineligible target triggers normal selection. A failed or partial answer cannot establish a pin. Evaluation and Batch runs bypass affinity.
* Set `session_affinity: false` on the alias to disable it. Clients cannot use the header to select a particular provider.

## Provider failover

Configure the alias in **Routing**. The client can narrow the overall call and usage limits. Every attempt must still satisfy the token, alias path, feature requirements, deadline and spending limits.

| Alias setting | Behavior |
| --- | --- |
| `failover_enabled` | Defaults to true. Disable it to return a provider failure immediately. |
| `failover_attempts` | Defaults to three, including the first call. Valid range 1–7. A pre-dispatch skip costs no attempt. |
| `retry_on` | Omitted or null enables all five causes. A list selects any subset of `connection_error`, `server_error`, `model_unavailable`, `upstream_failure` and `empty_response`. |
| `retry_rate_limits` | Defaults to true. A provider 429 without reported usage can switch targets. Local token and project limits always apply. |
| `retry_ambiguous` | Defaults to false. Opt in for timeouts and interrupted transport before output starts. The first call may still finish and be billed. |

Nested aliases use the smaller attempt limit and the intersection of permitted retries on the selected path. Failover reuses the original messages and applies the new target's request policy. If SearXNG has already returned results for the same request, eligible attempts reuse that evidence and count one search. Each new request searches independently. It never repeats a failed connection/model pair. An alias can also escalate a failed answer check under `max_attempts`. Across both policies the gateway dispatches at most seven answer calls, subject to the tighter `max_calls` limit including auxiliary calls.

The gateway inspects the start of a stream before delivery. A role-only event does not commit the response. A provider error before content can trigger failover. Once output begins the stream stays with that provider. Refusals, ordinary request errors and access failures stop retries. Direct requests keep their specified target. Dispatched Batch jobs never switch providers. Media generation has stricter retry limits because remote work can continue after disconnection.

## Delivery and accounting

* JSON uses `object: chat.completion`, `id`, `created`, `model` and indexed `choices` containing `message` and `finish_reason`. JSON and SSE return the requested alias as `model` for aliases and the upstream model ID for direct requests. To check which model served an alias, request `X-AI-Trace: true` with non-streaming JSON. Check `routing.requested` and apply your upstream allowlist to the final successful entry in `routing.attempts`. Treat refusal, truncation and content filtering as separate outcomes.
* `response_format` guides generation. An alias can enforce local `validation_schema` separately. [Local checks](../README.md#validate-answers-before-delivery) use a bounded schema subset. A provider accepting a schema does not guarantee local enforcement. The application must verify facts, exact quotes, supported claims and domain rules. A completed search event establishes that a search ran.
* `X-AI-Trace: true` adds `routing` on JSON execution results. Save `X-AI-Trace-ID` on admission. Early rejections may have no persisted trace. `usage` covers the returned answer. `routing.total_tokens` covers all dispatched attempts, classifiers and evaluators. Missing totals and unpriced costs are unknown. A subscription's estimated marginal cost for admission is separate from a measured dollar charge.
* Request `stream: true` for SSE. Use `stream_options: {"include_usage": true}` for usage when supported. Parse `data:` frames, join deltas by choice index, check the finish reason and require the final `[DONE]`. An in-band `error` or early EOF means delivery failed even after HTTP 200. Discard partial results. Validated aliases buffer until checks pass. For streaming, use the trace header and history for full accounting.
* A saved policy can escalate a failed local check within its attempt and call limits. Refusals and validation work exhaustion stop escalation. [Provider failover](#provider-failover) handles availability failures separately. Each dispatched call can consume quota. Cancellation stops local work and requests upstream interruption where possible. A provider may already have billed the request.

### Generated images

A Codex model with image generation available can return one or more images. The Codex adapter accepts text and supported image inputs. Image generation depends on the model, account and request.

* Read `choices[0].message.images` in the JSON response or saved job result. Each element is an object with `type` set to `image_url` and a self-contained `image_url.url` data URL. The media type is `image/png` or `image/gif` and the payload is base64. The assistant's `content` stays a string and can be empty for an image-only answer.
* For SSE, collect `choices[i].delta.images` by choice index, including chunks without text. Require the usual finish marker and successful completion before using the result.
* Images and text share the existing 8 MiB output budget, including base64 expansion. Treat images as sensitive answer content. An unusable generation can return `codex_image_unavailable`. Stored results follow normal job permissions, expiry and erasure. A trace contains the image count when available. Older text-only results cannot be reconstructed from traces.

## Correlating requests

Keep the response header `X-Request-ID` for operational diagnosis. It is a router-generated 16-character hexadecimal value, including on controlled rejections. An admitted generation also returns `X-AI-Trace-ID`, a 32-character hexadecimal ID. Use the trace ID for feedback and [workspace monitoring](monitoring.md). Neither ID grants access or provides idempotency. An HTTP 200 stream can still fail in-band. Wait for the completion marker and run your own output checks before reporting acceptance.

## Errors and retry decisions

Controlled failures have `{"error":{"code":"…","type":"…","message":"…"}}`. Use `error.code` for decisions. Human-readable messages may change. `X-Should-Retry: false` prevents automatic replay in clients that honor it. Disable transparent retries on model calls in the SDK, HTTP proxy and job runner.

When an HTTP provider rejects a call, `error.provider_status` holds its numeric status. For example, an upgrade request from the provider yields HTTP 502 with `error.code` set to `provider_unavailable` and `error.provider_status` set to `426`. Check the provider integration version before resubmitting. Job status and event responses preserve that number alongside `error.status`, the router status. The field is absent for local errors and when no upstream HTTP response was received. The router supplies the explanation and withholds raw provider errors.

For direct OpenAI calls, `error.provider_error` can include a provider `request_id`, a recognized `code` and `param`, or a router-classified `reason` such as `capacity` or `verification`. A capacity error calls for a later manual retry or a different target. A rejected parameter calls for checking the request against the selected variant. The provider request ID is separate from the router request and trace IDs. Jobs and Monitoring display these details when available. Historical failures retain only the data recorded at the time.

| Status | Examples | Caller action |
| --- | --- | --- |
| 400 | `cost_unbounded` | The gateway could not reserve a maximum charge. Check `error.cost_reason` and the message for the specific missing price or option. Repeating the same request will usually fail. |
| 429 | `cost_budget_exhausted` | Review [spending limits](costs.md). Check `error.cost_reason`, `error.reset_at` (Unix seconds) and `Retry-After` when supplied. A request larger than the entire budget needs a lower maximum charge or a higher limit. |
| 400, 413, 415, 422 | `unsupported_reasoning_effort`, `unsupported_validation_schema`, `request_too_large`, `expected_json`, `provider_rejected_request` | Check options, payload and preflight before changing the request. |
| 401, 403 | `invalid_api_key`, `alias_required`, `streaming_disabled` | Check token validity, identity and grants. |
| 404, 405 | `alias_not_found`, `model_not_found`, `endpoint_not_found`, `method_not_allowed` | Refresh discovery under the same credential and check the path or method. |
| 409 | `duplicate_request`, `workspace_changed`, `execution_expired`, `trace_not_completed` | Reconcile the original job or refresh authorization. A previous step may have consumed usage. |
| 429 | `provider_busy`, `project_limit`, `token_budget_pending`, `quota_unavailable`, `alias_call_limit` | Respect `Retry-After` when present. Check whether the limit is temporary, a budget gate or an incompatible request. |
| 400 | `video_model_required`, `unsupported_video_output`, `unsupported_video_options`, `unsupported_audio_input`, `unsupported_audio_format`, `audio_model_required`, `invalid_file` | Check the formats on a single variant and verify the attachment. |
| 400 | `image_instruction_required`, `image_source_required`, `image_inputs_required`, `invalid_image_input`, `image_pixels_exceeded`, `image_input_limit`, `image_model_input_limit`, `image_model_dimensions` | Check the instruction, image count, dimensions, type and decoded byte limits. |
| 400 | `invalid_image_mask`, `image_mask_size_mismatch`, `image_preservation_requires_mask`, `image_preservation_size_mismatch`, `image_preservation_unsupported` | Check PNG transparency, source dimensions and pixel protection requirements. |
| 400 | `unsupported_image_editing`, `unsupported_image_references`, `unsupported_image_mask` | Choose a compatible target or revise the requested inputs. |
| 403 | `image_generation_disabled`, `image_editing_disabled`, `image_references_disabled`, `image_mask_disabled` | Check connection, model, alias permissions. |
| 400 | `image_request_required`, `unsupported_image_output`, `unsupported_image_request`, `unsupported_image_options`, `image_prompt_too_long` | Select image output, check the target and supported settings, and use a single prompt for direct OpenAI generation. |
| 502 | `audio_output_missing`, `image_output_missing`, `image_size_mismatch`, `image_ratio_mismatch`, `image_preservation_failed`, `image_generation_incomplete`, `image_generation_refused`, `invalid_provider_file`, `video_output_missing` | The file could not be delivered. Check the trace before retrying. |
| 502 | `codex_image_unavailable`, `output_validation_failed`, `invalid_provider_response`, `provider_unavailable` | Withhold the result. Inspect the failed attempt and usage before deciding whether to start another job. |
| 503 | `provider_cooling_down` | Wait for `Retry-After` and check the account’s circuit status. An eligible alias can route around the paused model. |
| 503, 504 | `model_catalog_unavailable`, `no_eligible_model`, `configuration_unavailable`, `alias_deadline_exceeded`, `provider_timeout` | Inspect readiness, eligibility, traces and upstream health. Treat missing acknowledgement as an unknown outcome. |

Use one nonblank printable ASCII `Idempotency-Key` of at most 128 characters per logical generation. Admission records a keyed digest in PostgreSQL for 24-hour duplicate protection on the **same credential**, even across restarts. A repeated live Chat Completions key returns `409 duplicate_request` once it reaches duplicate checking. Earlier auth, capacity or policy checks can reject it first. The idempotency record contains no answer. When [exact response caching](#response-and-prompt-caching) is enabled, the separate in-memory cache can retain eligible answers for reuse and inspection by the workspace owner. A new key still allows a cache hit. To force a fresh generation, also send `X-AI-Cache: bypass`. The [jobs API](#background-inference) returns the original job and retains a successful result for a bounded time. Rotation, a different credential, expiry or restoring an earlier database snapshot can remove this protection. Do not rotate tokens or create new keys to resolve an ambiguous timeout. This mechanism cannot guarantee exactly-once provider delivery.
