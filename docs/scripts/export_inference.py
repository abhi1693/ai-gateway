"""Export the registered token HTTP routes without starting a worker or database."""

import argparse
import json
from pathlib import Path
from typing import Any

from catalog_sync.discovery import MODEL_PURPOSES
from config.settings import Settings
from fastapi.routing import APIRoute
from gateway import gateway
from inference.execution import Feedback
from protocols.chat_protocol import failure

DOCS = Path(__file__).resolve().parents[1]
JSON = "application/json"
FORM = "multipart/form-data"
TEXT = {"type": "string"}
FILE = {"type": "string", "format": "binary"}
CHAT_ROUTE = "chat/completions"
SPEECH_PATH = "/v1/audio/speech"
CANCEL_SUFFIX = "/cancel"
MODEL_ID = "<model>"
BATCH_ID = "<batch_id>"
RESPONSE_ID = "<response_id>"
GREETING = "Good morning."
FRENCH_REPLY = "Bonjour !"
CHAT_PATH = "/v1/" + CHAT_ROUTE
Obj = dict[str, Any]


def shape(value: Any) -> Obj:
    """Describe the fields shown in an example, leaving additional fields open."""
    if isinstance(value, dict):
        return {"type": "object", "properties": {k: shape(v) for k, v in value.items()}}
    if isinstance(value, list):
        return {"type": "array", "items": shape(value[0]) if value else {}}
    return {
        "type": {str: "string", bool: "boolean", int: "integer", float: "number"}[
            type(value)
        ]
    }


def media(value: Obj) -> Obj:
    return {"schema": shape(value), "example": value}


def error(status: int, code: str, description: str) -> Obj:
    body = json.loads(bytes(failure(status, code).body))
    return {"description": description, "content": {JSON: media(body)}}


def pagination(
    order: str = "desc", default: int = 20, maximum: int = 100
) -> tuple[Obj, ...]:
    return (
        {
            "in": "query",
            "name": "after",
            "schema": TEXT,
            "description": "Start after the last ID from the previous page.",
        },
        {
            "in": "query",
            "name": "limit",
            "schema": {
                "type": "integer",
                "minimum": 1,
                "maximum": maximum,
                "default": default,
            },
            "description": "Maximum number of results to return.",
        },
        {
            "in": "query",
            "name": "order",
            "schema": {**TEXT, "enum": ["asc", "desc"], "default": order},
            "description": "Sort in ascending or descending order.",
        },
    )


def request_media(path: str, body: Obj) -> Obj:
    spec = media(body)
    schema = spec["schema"]
    properties = schema["properties"]
    if path == "/v1/feedback":
        spec["schema"] = Feedback.model_json_schema()
        return spec
    if path != "/v1/conversations":
        schema["required"] = list(body)
    if "model" in properties:
        properties["model"][
            "description"
        ] = "Use an ID returned by List models for this task."
    if "messages" in properties:
        properties["messages"].update(
            minItems=1,
            description="The conversation in order, including the latest user turn.",
        )
        properties["messages"]["items"]["properties"]["content"] = {
            "anyOf": [
                TEXT,
                {"type": "array", "items": {"type": "object"}},
                {"type": "null"},
            ]
        }
    if "input" in properties and path != SPEECH_PATH:
        properties["input"] = {
            "anyOf": [TEXT, {"type": "array", "items": {}}],
            "description": "Text or input items for the selected model.",
        }
    if "metadata" in properties:
        properties["metadata"] = {
            "type": "object",
            "additionalProperties": TEXT,
            "description": "String key-value pairs for your application.",
        }
    if path in (CHAT_PATH, "/v1/messages", "/v1/responses"):
        properties["stream"] = {
            "type": "boolean",
            "default": False,
            "description": "Return server-sent events as the model generates output.",
        }
    if path in (CHAT_PATH, "/v1/responses"):
        properties["store"] = {
            "type": "boolean",
            "description": "Save the result for retrieval by ID.",
        }
    if path == SPEECH_PATH:
        properties["response_format"] = {
            **TEXT,
            "enum": ["mp3", "wav"],
            "default": "mp3",
        }
        properties["speed"] = {
            "type": "number",
            "minimum": 0.25,
            "maximum": 4,
            "default": 1,
        }
    if path == "/v1/batches":
        del schema["required"]
        properties["requests"].update(
            minItems=1,
            maxItems=100,
            description="Inline requests with unique custom IDs.",
        )
        properties["input_file_id"] = {
            **TEXT,
            "description": "ID of a JSONL batch file to use instead of inline requests.",
        }
        schema["oneOf"] = [{"required": ["requests"]}, {"required": ["input_file_id"]}]
    return spec


def response_content(path: str, result: Obj | str, stream: bool) -> Obj:
    content = (
        {result: {"schema": FILE}} if isinstance(result, str) else {JSON: media(result)}
    )
    if path == SPEECH_PATH:
        content["audio/wav"] = {"schema": FILE}
    if path in ("/v1/audio/transcriptions", "/v1/audio/translations"):
        content["text/plain"] = {"schema": TEXT}
    if stream:
        content["text/event-stream"] = {"schema": TEXT}
    return content


def operation_responses(
    route: APIRoute,
    method: str,
    result: Obj | str,
    description: str,
    *,
    accepted: bool,
    stream: bool,
) -> Obj:
    path = route.path_format
    content = response_content(path, result, stream)
    unauthorized = error(401, "invalid_api_key", "Invalid or missing API token.")
    success = {
        "description": "Successful response" if JSON in content else description,
        "content": content,
    }
    responses: Obj = {"200": success, "401": unauthorized}
    if accepted:
        responses["202"] = {
            **success,
            "description": "Accepted for processing. Check the status before fetching the result.",
        }
    if "{job_id}" in path:
        responses["404"] = error(
            404, "job_not_found", "No job with this ID is available to this token."
        )
    if path in ("/v1/jobs/{job_id}/result", "/v1/videos/{video_id}/content"):
        responses["409"] = error(
            409,
            "job_pending",
            "Processing is still in progress. Check the status before retrying.",
        )
        responses["410"] = error(410, "job_expired", "The saved result has expired.")
    if path == "/v1/models" and method == "GET":
        responses["400"] = error(
            400, "invalid_model_purpose", "Choose one supported purpose."
        )
        responses["503"] = error(
            503,
            "model_catalog_unavailable",
            "The model catalog is temporarily unavailable.",
        )
    if path in (CHAT_PATH, CHAT_PATH + "/validate") and method == "POST":
        responses["400"] = error(
            400, "invalid_token_limit", "Check the requested output token limit."
        )
        responses["404"] = error(
            404, "model_not_found", "Check the model ID against List models."
        )
    for code, detail in route.responses.items():
        if int(code) >= 400 and str(code) not in responses:
            responses[str(code)] = {"description": detail["description"]}
    return responses


def multipart_body(path: str, form: Obj) -> Obj:
    properties = {
        k: FILE if v is None else {**TEXT, "example": v} for k, v in form.items()
    }
    if path in ("/v1/audio/transcriptions", "/v1/audio/translations"):
        properties["response_format"] = {
            **TEXT,
            "enum": ["json", "text"],
            "default": "json",
        }
        properties["language"] = {
            **TEXT,
            "description": "Two or three lowercase letters identifying the source language.",
        }
    return {
        "required": True,
        "content": {
            FORM: {
                "schema": {
                    "type": "object",
                    "properties": properties,
                    "required": list(form),
                }
            }
        },
    }


def export() -> Obj:
    config = Settings.model_validate(
        {
            "providers": {"demo": {"base_url": "https://example.invalid/v1"}},
            "projects": {"demo": {"providers": ["demo"]}},
        }
    )
    app = gateway(config)
    routes = {
        (method, route.path_format): route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith("/v1/")
        for method in (route.methods or ())
    }
    paths: Obj = {}
    tags: list[str] = []
    model = {
        "id": "research",
        "object": "model",
        "created": 0,
        "owned_by": "router",
        "is_alias": True,
    }
    message = {"role": "user", "content": "Say hello in French."}
    chat = {"model": "research", "messages": [message]}
    answer = {"role": "assistant", "content": FRENCH_REPLY}
    completion = {
        "object": "chat.completion",
        "choices": [{"index": 0, "message": answer, "finish_reason": "stop"}],
    }
    messages = {**chat, "max_tokens": 128}
    inputs = {"model": "research", "input": message["content"]}
    metadata = {"metadata": {"topic": "greetings"}}
    job = {"object": "inference.job", "id": "<job_id>", "status": "queued"}
    video = {"object": "video", "id": "<video_id>", "status": "queued"}
    conversation = {"object": "conversation", "id": "<conversation_id>", **metadata}
    batch = {
        "object": "batch",
        "id": BATCH_ID,
        "request_counts": {"total": 1, "completed": 0, "failed": 0},
    }
    msg_batch = {
        "type": "message_batch",
        "id": BATCH_ID,
        "processing_status": "in_progress",
    }
    file = {"object": "file", "id": "<file_id>", "purpose": "batch"}
    upload = {"object": "upload", "id": "<upload_id>", "status": "pending"}
    response = {
        "object": "response",
        "id": RESPONSE_ID,
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": FRENCH_REPLY}],
            }
        ],
    }
    item = {
        "id": "<item_id>",
        "type": "message",
        "role": "user",
        "status": "completed",
        "content": [{"type": "input_text", "text": message["content"]}],
    }
    listing = {"object": "list", "data": []}
    image = {"data": [{"b64_json": "<base64-image>"}]}
    prompt = "A lighthouse in morning fog"
    speech = {"text": GREETING}
    purpose = {
        "name": "purpose",
        "in": "query",
        "description": "Filter by task. Use the same purpose for list and detail requests.",
        "schema": {**TEXT, "enum": list(MODEL_PURPOSES), "default": "chat"},
    }
    key = {
        "name": "Idempotency-Key",
        "in": "header",
        "description": "Reuse the same key when retrying this submission. Choose a fresh key for new work.",
        "schema": {**TEXT, "maxLength": 128, "minLength": 1},
    }

    def add(
        method: str,
        path: str,
        title: str,
        description: str,
        result: Obj | str,
        body: Obj | None = None,
        *,
        form: Obj | None = None,
        params: tuple[Obj, ...] = (),
        accepted: bool = False,
        stream: bool = False,
        optional: bool = False,
    ) -> Obj:
        path = "/v1/" + path
        route = routes.pop((method, path))
        if group not in tags:
            tags.append(group)
        op_id = "".join(w.capitalize() for w in title.split())
        fields = [
            {
                "in": "path",
                "name": name,
                "required": True,
                "schema": TEXT,
                "description": (
                    "Use the full model ID or alias from List models."
                    if name == "model_id"
                    else "The "
                    + name.removesuffix("_id")
                    + " ID returned by the gateway."
                ),
            }
            for name in route.param_convertors
        ]
        op: Obj = {
            "tags": [group],
            "summary": title,
            "operationId": op_id[0].lower() + op_id[1:],
            "description": description,
            "parameters": [*fields, *params],
            "responses": operation_responses(
                route, method, result, description, accepted=accepted, stream=stream
            ),
        }
        if body is not None:
            spec = request_media(path, body)
            op["requestBody"] = {"required": not optional, "content": {JSON: spec}}
        if form:
            op["requestBody"] = multipart_body(path, form)
        paths.setdefault(path, {})[method.lower()] = op
        return op

    group = "Models"
    add(
        "GET",
        "models",
        "List models",
        "Find the models and aliases available to your token. By default the list shows chat targets. Copy an id into the model field of your request.",
        {"object": "list", "data": [model]},
        params=(purpose,),
    )
    detail = add(
        "GET",
        "models/{model_id}",
        "Get model",
        "Inspect one model or alias for a task. Preserve the slash in a provider-qualified ID.",
        model,
        params=(purpose,),
    )
    detail["responses"]["404"] = error(
        404, "model_not_found", "No matching model is visible for this purpose."
    )
    add(
        "OPTIONS",
        "models",
        "List model filters",
        "Check which task filters this token can use before listing models.",
        {
            "object": "capabilities",
            "method": "GET",
            "query": {"purpose": list(MODEL_PURPOSES)},
        },
    )

    group = "Chat"
    add(
        "POST",
        CHAT_ROUTE,
        "Create chat completion",
        "Send a conversation to a chat model or alias. Read choices[0].message.content for the reply, or set stream to true for server-sent events.",
        completion,
        chat,
        stream=True,
    )
    add(
        "POST",
        "chat/completions/validate",
        "Validate chat completion",
        "Check whether a chat request can run without generating a reply. Inspect valid even when the HTTP status is 200.",
        {
            "object": "chat.completion.validation",
            "valid": True,
            "eligible_candidates": 1,
            "inference_performed": False,
        },
        chat,
    )
    add(
        "OPTIONS",
        CHAT_ROUTE,
        "Inspect chat capabilities",
        "Check request limits and supported options. Supply a model to inspect its routing capabilities.",
        {"object": "capabilities", "method": "POST"},
        params=(
            {
                "name": "model",
                "in": "query",
                "schema": TEXT,
                "description": "A model ID or alias.",
            },
        ),
    )
    add(
        "GET",
        CHAT_ROUTE,
        "List saved completions",
        "List completions saved with store set to true.",
        listing,
        params=pagination(order="asc"),
    )
    saved = "chat/completions/{completion_id}"
    add(
        "GET",
        saved,
        "Get saved completion",
        "Retrieve a stored reply using its completion ID.",
        completion,
    )
    add(
        "POST",
        saved,
        "Update saved completion",
        "Replace the metadata on a saved completion. Include any existing keys you want to keep.",
        {**completion, **metadata},
        metadata,
    )
    add(
        "GET",
        saved + "/messages",
        "List saved messages",
        "Read the input messages saved with a completion.",
        {"object": "list", "data": [message]},
        params=pagination(order="asc"),
    )
    add(
        "DELETE",
        saved,
        "Delete saved completion",
        "Remove a stored completion and its saved messages.",
        {"id": "<completion_id>", "deleted": True},
    )

    group = "Responses"
    add(
        "POST",
        "responses",
        "Create response",
        "Send text or input items to a model. Read the output items for generated messages and tool calls.",
        response,
        inputs,
        stream=True,
    )
    add(
        "POST",
        "responses/input_tokens",
        "Count response tokens",
        "Use a direct model ID to count input tokens before requesting a response.",
        {"object": "response.input_tokens", "input_tokens": 6},
        {**inputs, "model": MODEL_ID},
    )
    add(
        "POST",
        "responses/compact",
        "Compact response history",
        "Summarize prior turns for a shorter context. Pass the returned output into the next request with the same token.",
        {
            "object": "response.compaction",
            "output": [
                {"type": "compaction", "encrypted_content": "<encrypted-content>"}
            ],
        },
        inputs,
    )
    saved = "responses/{response_id}"
    add(
        "GET",
        saved,
        "Get response",
        "Retrieve a stored response by its response ID.",
        response,
    )
    add(
        "GET",
        saved + "/input_items",
        "List response inputs",
        "Inspect the items supplied to a stored response.",
        {"object": "list", "data": [item]},
        params=pagination(),
    )
    add(
        "POST",
        saved + CANCEL_SUFFIX,
        "Cancel response",
        "Request cancellation of a background response.",
        {"id": RESPONSE_ID, "status": "cancelled"},
    )
    add(
        "DELETE",
        saved,
        "Delete response",
        "Remove a stored response by ID.",
        {"object": "response.deleted", "id": RESPONSE_ID, "deleted": True},
    )

    group = "Conversations"
    saved = "conversations/{conversation_id}"
    add(
        "POST",
        "conversations",
        "Create conversation",
        "Start a conversation for use with Responses. Optionally supply metadata and initial items.",
        conversation,
        metadata,
        optional=True,
    )
    add(
        "GET",
        saved,
        "Get conversation",
        "Read conversation metadata. Use List conversation items to retrieve the turns.",
        conversation,
    )
    add(
        "POST",
        saved,
        "Update conversation",
        "Replace the metadata attached to a conversation.",
        conversation,
        metadata,
    )
    add(
        "DELETE",
        saved,
        "Delete conversation",
        "Remove a conversation by ID.",
        {"object": "conversation.deleted", "id": "<conversation_id>", "deleted": True},
    )
    add(
        "GET",
        saved + "/items",
        "List conversation items",
        "Read a page of messages and other items in a conversation.",
        {"object": "list", "data": [item]},
        params=pagination(),
    )
    add(
        "POST",
        saved + "/items",
        "Add conversation items",
        "Append items to an existing conversation without generating a model reply.",
        {"object": "list", "data": [item]},
        {"items": [{"type": "message", **message}]},
    )
    add(
        "GET",
        saved + "/items/{item_id}",
        "Get conversation item",
        "Retrieve one item using its conversation and item IDs.",
        item,
    )
    add(
        "DELETE",
        saved + "/items/{item_id}",
        "Delete conversation item",
        "Remove a single item and return the conversation metadata.",
        conversation,
    )

    group = "Messages"
    add(
        "POST",
        "messages",
        "Create message",
        "Use the Anthropic Messages format. Set max_tokens to bound the reply and read content for the returned blocks.",
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": FRENCH_REPLY}],
        },
        messages,
        stream=True,
    )
    add(
        "POST",
        "messages/count_tokens",
        "Count message tokens",
        "Use a direct model ID to count tokens for an Anthropic Messages input before generating a reply.",
        {"input_tokens": 6},
        {**chat, "model": MODEL_ID},
    )
    group = "Embeddings and ranking"
    add(
        "POST",
        "embeddings",
        "Create embeddings",
        "Choose a model with purpose=embedding. Each returned index identifies the corresponding input.",
        {
            "object": "list",
            "data": [
                {"object": "embedding", "index": 0, "embedding": [0.12, -0.04, 0.31]}
            ],
        },
        {"model": MODEL_ID, "input": "A quiet harbor"},
    )
    add(
        "POST",
        "rerank",
        "Rerank documents",
        "Choose a model with purpose=rerank. Match each result index to its position in the original documents array.",
        {
            "results": [
                {"index": 1, "relevance_score": 0.96},
                {"index": 0, "relevance_score": 0.12},
            ]
        },
        {
            "model": MODEL_ID,
            "query": "Where do ships dock?",
            "documents": ["A hillside", "A harbor"],
        },
    )
    add(
        "POST",
        "moderations",
        "Check content",
        "Choose a model with purpose=moderation and inspect the flags for each input.",
        {"results": [{"flagged": False}]},
        {"model": MODEL_ID, "input": GREETING},
    )
    group = "Decisions"
    add(
        "POST",
        "systemone",
        "Run System One",
        "Choose a model with purpose=decision. Supply the state to evaluate and a named question for each decision.",
        {
            "model": "jev-1.14.0",
            "answers": {"billing": {"type": "noul", "noul": 0.98}},
            "usage": {"input_tokens": 12, "output_tokens": 1},
        },
        {
            "model": "decisions/jev-latest",
            "state": "I was charged twice",
            "questions": {
                "billing": {"type": "noul", "instructions": "Is this about billing?"}
            },
        },
    )
    add(
        "OPTIONS",
        "systemone",
        "Inspect decision capabilities",
        "Check supported question types and the maximum request size.",
        {
            "object": "capabilities",
            "method": "POST",
            "required": ["model", "state", "questions"],
        },
    )
    group = "Images"
    add(
        "POST",
        "images/generations",
        "Generate image",
        "Choose a model with purpose=image and describe the image. Decode b64_json to save the result.",
        image,
        {"model": MODEL_ID, "prompt": prompt},
    )
    add(
        "POST",
        "images/edits",
        "Edit image",
        "Upload the source image with a prompt describing the change. Choose an image model that supports edits.",
        image,
        form={"model": MODEL_ID, "image": None, "prompt": "Change the sky to sunset."},
    )
    add(
        "POST",
        "images/variations",
        "Create image variation",
        "Upload a source image to a model that supports variations.",
        image,
        form={"model": MODEL_ID, "image": None},
    )
    group = "Audio"
    add(
        "POST",
        "audio/transcriptions",
        "Transcribe audio",
        "Choose a model with purpose=transcription. Upload a recording as a file to get the transcript.",
        speech,
        form={"model": MODEL_ID, "file": None},
    )
    add(
        "POST",
        "audio/translations",
        "Translate audio",
        "Choose a model with purpose=translation and upload the recording to translate into English.",
        speech,
        form={"model": MODEL_ID, "file": None},
    )
    add(
        "POST",
        "audio/speech",
        "Generate speech",
        "Use purpose=speech to find a model and its voices. Save the response as an MP3 file or request wav with response_format.",
        "audio/mpeg",
        {"model": MODEL_ID, "voice": "<voice>", "input": GREETING},
    )
    group = "Videos"
    add(
        "POST",
        "videos",
        "Create video",
        "Choose a model with purpose=video and submit a prompt. Poll the returned video ID until the video is ready.",
        video,
        {"model": MODEL_ID, "prompt": prompt},
        accepted=True,
        params=(key,),
    )
    add(
        "GET",
        "videos",
        "List videos",
        "List video generation requests visible to your token.",
        listing,
        params=pagination(default=50),
    )
    add(
        "GET",
        "videos/{video_id}",
        "Get video",
        "Check the generation status and progress before downloading the video.",
        video,
    )
    add(
        "GET",
        "videos/{video_id}/content",
        "Download video",
        "Download the completed video as MP4 bytes.",
        "video/mp4",
    )
    add(
        "DELETE",
        "videos/{video_id}",
        "Delete video",
        "Cancel generation or remove a saved video result.",
        {"object": "video", "id": "<video_id>"},
        accepted=True,
    )
    group = "Jobs"
    saved = "jobs/{job_id}"
    add(
        "POST",
        "jobs",
        "Create job",
        "Queue a non-streaming Chat Completions request. Use the job ID to check progress or fetch the result.",
        job,
        chat,
        params=(key,),
        accepted=True,
    )
    add(
        "OPTIONS",
        "jobs",
        "Inspect job capabilities",
        "Check queue and retention limits before submitting a job.",
        {
            "object": "inference.job.capabilities",
            "input": CHAT_PATH,
            "stream": False,
        },
    )
    add("GET", "jobs", "List jobs", "List recent jobs for your token.", listing)
    add(
        "GET",
        saved,
        "Get job",
        "Check the current job status. Fetch the result when status is succeeded.",
        job,
    )
    add(
        "GET",
        saved + "/events",
        "Watch job events",
        "Subscribe to status changes as server-sent events. Fetch the answer separately from the result endpoint.",
        "text/event-stream",
    )
    add(
        "GET",
        saved + "/result",
        "Get job result",
        "Retrieve the saved response from a successful job before its retention period ends.",
        completion,
    )
    add(
        "POST",
        saved + "/continue",
        "Continue job",
        "Append a follow-up to the saved conversation and queue another job.",
        job,
        {"content": "Now say it in Spanish."},
        params=(key,),
        accepted=True,
    )
    add(
        "POST",
        saved + "/restart",
        "Restart job",
        "Queue the saved request again with an empty body. Use a new idempotency key for the new run.",
        job,
        params=(key,),
        accepted=True,
    )
    add(
        "DELETE",
        saved,
        "Cancel or erase job",
        "Cancel pending work or erase the saved answer of a completed job.",
        {"object": "inference.job", "id": "<job_id>"},
        accepted=True,
    )

    group = "Batches"
    saved = "batches/{batch_id}"
    add(
        "POST",
        "batches",
        "Create batch",
        "Submit up to 100 Chat Completions requests. Give each one a unique custom_id to match results. Supply either inline requests or an uploaded input_file_id.",
        batch,
        {"requests": [{"custom_id": "greeting", "body": chat}]},
        params=(key,),
    )
    add(
        "GET",
        "batches",
        "List batches",
        "Find recent batches and their request counts.",
        listing,
    )
    add(
        "GET",
        saved,
        "Get batch",
        "Check request counts and look up the output and error file IDs.",
        batch,
    )
    add(
        "POST",
        saved + CANCEL_SUFFIX,
        "Cancel batch",
        "Stop pending requests in the batch. Check individual outcomes for work that already finished.",
        batch,
    )
    group = "Message batches"
    saved = "messages/batches/{batch_id}"
    add(
        "POST",
        "messages/batches",
        "Create message batch",
        "Submit non-streaming Anthropic Messages requests. Assign each request a unique custom_id and put its message body in params.",
        msg_batch,
        {"requests": [{"custom_id": "greeting", "params": messages}]},
        params=(key,),
    )
    add(
        "GET",
        "messages/batches",
        "List message batches",
        "Page through Anthropic message batches visible to your token.",
        {"data": [], "has_more": False},
    )
    add(
        "GET",
        saved,
        "Get message batch",
        "Check processing_status and request_counts before reading the results.",
        msg_batch,
    )
    add(
        "POST",
        saved + CANCEL_SUFFIX,
        "Cancel message batch",
        "Request cancellation of pending messages in a batch.",
        {"type": "message_batch", "id": BATCH_ID},
    )
    add(
        "GET",
        saved + "/results",
        "Read message results",
        "Read one JSON record per line and match each result by custom_id.",
        "application/x-jsonl",
    )
    add(
        "DELETE",
        saved,
        "Delete message batch",
        "Remove a message batch by ID.",
        {"type": "message_batch_deleted", "message_batch_id": BATCH_ID},
    )
    group = "Files"
    saved = "files/{file_id}"
    add(
        "POST",
        "files",
        "Upload batch file",
        "Upload a JSONL file with one Chat Completions request per line. Pass the returned ID as input_file_id when creating a batch.",
        file,
        form={"purpose": "batch", "file": None},
    )
    add(
        "GET",
        "files",
        "List files",
        "Find available batch files and their IDs.",
        listing,
        params=pagination(default=50, maximum=10000),
    )
    add(
        "GET",
        saved,
        "Get file",
        "Read file metadata without downloading its contents.",
        file,
    )
    add(
        "GET",
        saved + "/content",
        "Download file",
        "Download the input, output or error records as newline-delimited JSON.",
        "application/jsonl",
    )
    add(
        "DELETE",
        saved,
        "Delete input file",
        "Remove an uploaded batch input file.",
        {"object": "file", "id": "<file_id>", "deleted": True},
    )
    group = "Uploads"
    saved = "uploads/{upload_id}"
    add(
        "POST",
        "uploads",
        "Start upload",
        "Start a multipart upload for a batch file. Set bytes to the exact file size and finish within one hour.",
        upload,
        {
            "filename": "requests.jsonl",
            "purpose": "batch",
            "mime_type": "application/jsonl",
            "bytes": 1024,
        },
    )
    add(
        "POST",
        saved + "/parts",
        "Add upload part",
        "Send a chunk in the data field. Keep the returned part ID for assembly.",
        {"id": "<part_id>", "object": "upload.part", "upload_id": "<upload_id>"},
        form={"data": None},
    )
    add(
        "POST",
        saved + "/complete",
        "Complete upload",
        "Submit part IDs in file order. Use the resulting file ID to create a batch.",
        {**upload, "status": "completed", "file": file},
        {"part_ids": ["<part_id>"]},
    )
    add(
        "POST",
        saved + CANCEL_SUFFIX,
        "Cancel upload",
        "Discard an unfinished upload and its parts.",
        {**upload, "status": "cancelled"},
    )
    group = "Traces"
    add(
        "GET",
        "traces",
        "List traces",
        "Read up to 50 recent execution summaries for this token. The history excludes prompts and answers.",
        {"data": [], "quality": {}},
    )
    add(
        "GET",
        "traces/{trace_id}",
        "Get trace",
        "Use the X-AI-Trace-ID response header to look up a retained execution with the same token.",
        {"trace_id": "<trace_id>"},
    )
    add(
        "POST",
        "feedback",
        "Record feedback",
        "Rate a delivered answer using its trace ID. Submitting again replaces the previous rating.",
        {"recorded": True},
        {
            "trace_id": "0123456789abcdef0123456789abcdef",
            "accepted": False,
            "reason": "incomplete",
            "score": 0.3,
        },
    )

    if routes:
        raise ValueError(f"Undocumented inference routes: {list(routes)}")
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "AI Gateway inference API",
            "version": json.loads((DOCS.parent / "backend/package.json").read_text())[
                "version"
            ],
            "description": "Workspace API token operations. Examples show selected fields. Additional fields and supported options depend on the model.",
        },
        "security": [{"gatewayToken": []}],
        "components": {
            "securitySchemes": {"gatewayToken": {"type": "http", "scheme": "bearer"}}
        },
        "tags": [{"name": tag} for tag in tags],
        "paths": paths,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    output = DOCS / "static/inference.openapi.json"
    content = json.dumps(export(), indent=2) + "\n"
    if parser.parse_args().check:
        if output.read_text() != content:
            raise SystemExit("Regenerate the inference OpenAPI document.")
    else:
        output.write_text(content)
