"""Parsing and error responses shared by discovery, preflight and execution."""

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, NamedTuple

from api import console
from concurrency.async_work import LARGE, compute, sized_compute
from costs import messages as cost_messages
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from inference import policies, routing, searxng
from media import (
    content_files,
    image_edits,
    image_generation,
    image_inputs,
    speech,
    transcription,
    uploads,
)
from protocols import claude_messages, codex_chat, moderation, registry, rerank
from protocols.base import MAX_MESSAGES
from protocols.contracts import unique_object
from providers.base import model_id
from providers.provider_errors import explanation

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from config.settings import Alias, Settings
    from fastapi import Request
    from identity.token_policy import Meter
    from starlette.datastructures import Headers
    from starlette.types import Scope
    from storage.conversations import Conversation

TASK_LIMIT = 2048
QUESTION_TYPES = {"choice", "score", "noul"}
ROLES = ("user", "assistant", "developer", "system")
INPUT_LIMIT = content_files.TEXT_LIMIT
FIELDS = {
    *policies.LIMIT_FIELDS,
    "task_id",
    "validation_schema",
    "routing_task",
    "model",
    "provider",
    "messages",
    "stream",
    "stream_options",
    "max_tokens",
    "max_completion_tokens",
    "temperature",
    "top_p",
    "stop",
    "seed",
    "frequency_penalty",
    "presence_penalty",
    "response_format",
    "reasoning_effort",
    "web_search_options",
    "include_input",
    "modalities",
    "image",
    "video",
    "audio",
    "output_file",
}


def qualified_model(connection: str, model: str) -> str:
    return f"{connection}/{model}"


def is_alias(
    cfg: "Settings",
    model: str,
    headers: "Headers",
    data: "dict[str, Any] | None" = None,
) -> bool:
    # Reserved names cannot be redirected with a provider override. A qualified
    # provider ID remains unambiguous even if its model matches an alias name.
    return model in cfg.aliases or (
        "/" not in model
        and "x-ai-provider" not in headers
        and "provider" not in (data or {})
    )


class AliasOptions(NamedTuple):
    task_id: str | None
    task: str | None
    schema: dict[str, Any] | None


def normalize_chat_options(data: "dict[str, Any]", *, routed: bool) -> "AliasOptions":
    """Remove gateway-only fields and validate options before provider selection."""
    task_id = data.pop("task_id", None)
    task = data.pop("routing_task", None)
    if "validation_schema" in data and (
        not routed or not isinstance(data["validation_schema"], dict)
    ):
        raise HTTPException(400, "invalid_validation_schema")
    schema = data.pop("validation_schema", None)
    if task_id and not routed:
        raise HTTPException(400, "task_id_requires_alias")
    if task and not routed:
        raise HTTPException(400, "routing_task_requires_intent_alias")

    policies.validated_response_format(data)
    if "stream_options" in data:
        options = data["stream_options"]
        if (
            not isinstance(options, dict)
            or options.keys() - {"include_usage"}
            or type(options.get("include_usage", False)) is not bool
        ):
            raise HTTPException(400, "invalid_stream_options")
        if not data.get("stream"):
            del data["stream_options"]
    return AliasOptions(task_id, task, schema)


def chat_target(data: "dict[str, Any]", headers: "Headers") -> str | None:
    """Strip gateway-only fields before policy checks and upstream translation."""
    model = data["model"]
    targets = headers.getlist("x-ai-provider")
    if "provider" in data:
        targets.append(data.pop("provider"))
    if len(targets) > 1:
        raise ValueError
    if "/" in model:
        name, model = model.split("/", 1)
        if targets and targets[0] != name:
            raise ValueError
        targets = [name]
    if not targets:
        return None
    if not isinstance(targets[0], str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,48}", targets[0]
    ):
        raise ValueError
    data["model"] = model_id(model)
    return targets[0]


def direct_target(data: "dict[str, Any]", headers: "Headers") -> str:
    """A direct request must identify a provider instead of relying on alias routing."""
    name = chat_target(data, headers)
    if name is None:
        raise ValueError("Missing provider")
    return name


class ProviderRejection(HTTPException):
    """Carry the provider HTTP code through a nested classifier or evaluator."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        provider_status: int | None,
        provider_error: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code, detail, headers=headers)
        self.provider_status = provider_status
        self.provider_error = provider_error


def provider_hint(status: int, detail: dict[str, Any] | None = None) -> str:
    """Only router-authored explanations may reach an API client or the UI."""
    if hint := explanation(detail):
        return hint
    if 300 <= status < 400:
        return "The provider redirected the request. Check the configured endpoint."
    if 500 <= status < 600:
        return "The provider reported a service error. Check its availability and usage before retrying."
    return {
        400: "The provider rejected the request. Check the model and request options.",
        401: "The provider rejected authentication. Reconnect the account or check its API key.",
        402: "Check the provider account’s billing and available credits.",
        403: "The provider denied access. Check the account’s permissions and model access.",
        404: "The provider could not find the requested resource. Check the endpoint and model catalog.",
        405: "Check that the provider endpoint accepts this request method.",
        408: "The provider timed out. Check usage before retrying.",
        413: "The provider rejected the request size. Reduce the input.",
        422: "The provider could not process the request. Check the model and request options.",
        426: "The provider requires a newer client or protocol. Update the provider integration before retrying.",
        429: "Check the provider’s rate limits and remaining quota.",
    }.get(status, "Check the provider endpoint and account settings.")


def failure(
    status: int,
    code: str,
    retry_after: int | None = None,
    *,
    provider_status: int | None = None,
    provider_error: dict[str, Any] | None = None,
    cost_reason: str | None = None,
    reset_at: int | None = None,
) -> JSONResponse:
    # A validation rejection or interrupted transport may already have incurred
    # usage. An SDK retry must never silently replay the entire alias.
    headers = {"Cache-Control": "no-store", "X-Should-Retry": "false"}
    if status == 429 or retry_after:
        headers["Retry-After"] = str(min(31536000, max(1, retry_after or 1)))
    message = content_files.FILE_ERRORS.get(code) or codex_chat.ERROR_MESSAGES.get(
        code, code.replace("_", " ")
    )
    if code == "invalid_tool_history":
        message = "Supply one function_call_output per pending call_id before continuing. Remove duplicate or unmatched results."
    if code == "native_connection_required":
        message = "Use a direct connection for this provider. Prefix the model with the connection name or set X-AI-Provider."
    if code == "unsupported_responses_options":
        message = "Use reasoning effort, text format and client-side function options supported by this connection. Remove extra fields or choose a native Responses connection."
    if code == "invalid_token_count_request":
        message = "Supply a direct model and inline input or messages. Omit output token limits, streaming, sampling and storage options when counting tokens."
    if code == "unsupported_compaction_input":
        message = "Automatic compaction supports plain text history without tool calls, media or per-request routing limits."
    if code == "invalid_background_request":
        message = "Background responses require non-streaming inline input. Omit conversation and set store to true or omit it."
    if code == "invalid_native_request":
        message = "Check the native request fields. Use inline inputs and client-side tools. For continuation, use a gateway-stored response ID without conversation. Hosted tools are unavailable."
    if code == "forced_tool_choice_not_supported":
        message = (
            'This model cannot force a tool call. Set tool_choice to "auto" or omit it.'
        )
    error: dict[str, Any] = {"message": message, "type": code, "code": code}
    error.update(cost_messages.explanation(code, cost_reason, reset_at))
    if provider_status is not None:
        error["provider_status"] = provider_status
        if provider_error:
            error["provider_error"] = provider_error
        error["message"] = (
            f"Provider HTTP {provider_status}. {provider_hint(provider_status, provider_error)}"
        )
    console.annotate(
        error=code,
        provider_status=provider_status,
        provider_error=provider_error,
        cost_reason=error.get("cost_reason"),
    )
    return JSONResponse({"error": error}, status_code=status, headers=headers)


def rejection(exc: "HTTPException") -> "JSONResponse":
    wait = (exc.headers or {}).get("Retry-After")
    return failure(
        exc.status_code,
        (
            "workspace_changed"
            if exc.status_code == 409
            and exc.detail
            not in {"duplicate_request", "execution_expired", "trace_not_completed"}
            else exc.detail
        ),
        int(wait) if wait and wait.isdecimal() and len(wait) <= 10 else None,
        cost_reason=getattr(exc, "cost_reason", None),
        reset_at=getattr(exc, "reset_at", None),
        provider_error=(
            exc.provider_error if isinstance(exc, ProviderRejection) else None
        ),
        provider_status=(
            exc.provider_status if isinstance(exc, ProviderRejection) else None
        ),
    )


DECISION_FIELDS = {"model", "provider", "state", "questions"}


def decision_result(result: object, questions: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(result, dict) or not result.get("model"):
        raise ValueError
    answers = result.get("answers")
    usage = result.get("usage")
    if not isinstance(answers, dict) or answers.keys() != questions.keys():
        raise ValueError
    for key, answer in answers.items():
        if not isinstance(answer, dict) or answer.get("type") != questions[key]["type"]:
            raise ValueError
    if (
        not isinstance(usage, dict)
        or not {"input_tokens", "output_tokens"} <= usage.keys()
    ):
        raise ValueError
    counts = {key: usage[key] for key in ("input_tokens", "output_tokens")}
    if any(type(n) is not int or not 0 <= n <= 10**12 for n in counts.values()):
        raise ValueError
    return {"model": model_id(result.get("model")), "answers": answers, "usage": counts}


def media_type(request: "Request") -> str:
    return request.headers.get("content-type", "").partition(";")[0].strip().lower()


def is_json_request(request: "Request") -> bool:
    return media_type(request) == "application/json"


def is_edit_upload(request: "Request") -> bool:
    return (
        request.scope.get("image_endpoint") in image_edits.SOURCE_PATHS
        and media_type(request) == "multipart/form-data"
    )


async def payload(
    request: "Request", decision: bool = False, *, allow_tools: bool = False
) -> "dict[str, Any] | JSONResponse":
    try:
        result = await _read_payload(request, decision, allow_tools)
        if not isinstance(result, (dict, JSONResponse)):
            raise TypeError("Unexpected request payload")
        return result
    except OverflowError:
        return failure(413, "request_too_large")
    except content_files.FileProblem as exc:
        return failure(400, content_files.problem_code(exc))
    except (TypeError, ValueError, RecursionError, TimeoutError):
        return failure(400, "invalid_request")


async def bounded_body(request: "Request", limit: int) -> "AsyncGenerator[bytes,None]":
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise OverflowError
        yield chunk


async def read_bounded_body(request: "Request", limit: int) -> bytes:
    return b"".join([chunk async for chunk in bounded_body(request, limit)])


def image_payload(
    body: dict[str, Any] | bytes | bytearray, endpoint: str
) -> dict[str, Any]:
    if isinstance(body, dict):
        size = len(json.dumps(body, ensure_ascii=False).encode())
    else:
        size = len(body)
        body = json.loads(body, object_pairs_hook=unique_object)
    view = image_generation.parse(body, endpoint=endpoint)
    return validate_payload(view, size, decision=False, allow_tools=False)


async def _transcription_upload(
    request: "Request", stream: "AsyncGenerator[bytes, None]"
) -> dict[str, Any]:
    request.scope["audio_upload"], view = await uploads.multipart(
        request.headers, stream, transcription.fields, max_files=1
    )
    if request.scope["transcription_request"] == "translation":
        if "language" in view:
            raise content_files.FileProblem("unsupported_translation_options")
        view["_translation"] = True
    return view


async def _read_payload(
    request: "Request", decision: bool, allow_tools: bool
) -> object:
    endpoint = request.scope.get("image_endpoint")
    limit = (
        INPUT_LIMIT
        if decision
        or request.scope.get("compact_request")
        or request.scope.get("speech_request")
        or endpoint == image_generation.PATH
        else content_files.WIRE_LIMIT
    )
    stream = bounded_body(request, limit)
    body = bytearray()
    edit = None
    async with asyncio.timeout(15):
        if request.scope.get("transcription_request"):
            return await _transcription_upload(request, stream)
        if is_edit_upload(request):
            edit = await uploads.multipart(request.headers, stream, image_edits.fields)
        else:
            async for chunk in stream:
                body.extend(chunk)
    if edit is not None:
        return await compute(image_payload, edit, request.scope["image_endpoint"])
    return await _decode_payload(request, body, decision, allow_tools)


async def _decode_payload(
    request: "Request", body: bytearray, decision: bool, allow_tools: bool
) -> object:
    if request.scope.get("compact_request"):
        from inference import compaction

        return await compaction.read(request, body)
    if request.scope.get("rerank_request"):
        return await compute(rerank.parse, body)
    if request.scope.get("moderation_request"):
        return await compute(moderation.parse, body)
    if request.scope.get("speech_request"):
        return await compute(speech.parse, body)
    if endpoint := request.scope.get("image_endpoint"):
        return await compute(image_payload, body, endpoint)
    if request.scope.get("embedding_request"):
        from protocols.embeddings import parse as parse_embedding

        request.scope["embedding_body"], view = await compute(parse_embedding, body)
        return view
    if protocol := request.scope.get("native_protocol"):
        return await _read_native(request, body, protocol)
    meter = (
        request.scope.get("token_meter")
        if request.scope.get("path")
        in ("/v1/chat/completions", "/v1/chat/completions/validate")
        else None
    )
    if len(body) >= LARGE:
        return await compute(
            parse, body, decision, allow_tools, meter=meter, scope=request.scope
        )
    return parse(body, decision, allow_tools, meter=meter, scope=request.scope)


def _response_options(native_body: dict[str, Any], scope: "Scope") -> None:
    if "context_management" in native_body:
        from inference.auto_compaction import options

        options(native_body, scope)
    background = native_body.pop("background", False)
    if type(background) is not bool:
        raise ValueError
    if background:
        if (
            native_body.get("stream")
            or "conversation" in native_body
            or native_body.get("store", True) is not True
        ):
            raise HTTPException(400, "invalid_background_request")
        scope["background_response"] = True


async def _expand_input(
    scope: "Scope", native_body: dict[str, Any], size: int, previous_id: str | None
) -> "tuple[int, str|None, Conversation|None]":
    from storage.conversations import load

    conversation = None
    if "previous_response_id" in native_body:
        from storage.response_store import expand_previous

        previous_id = native_body.pop("previous_response_id")
        if previous_id is not None:
            size = await expand_previous(scope["token_meter"], previous_id, native_body)
    if "conversation" in native_body:
        key = native_body.pop("conversation")
        if isinstance(key, dict) and set(key) == {"id"}:
            key = key["id"]
        conversation = await load(scope["token_meter"], key)
    return size, previous_id, conversation


async def _read_native(
    request: "Request", body: bytearray, protocol: str
) -> dict[str, Any] | JSONResponse:
    try:
        size = len(body)
        conversation = None
        previous_id = request.scope.get("job_previous_id")
        native_body: bytearray | dict[str, Any] = body
        if protocol in ("responses", "responses/input_tokens"):
            from inference.compaction import decode_input

            native_body = await sized_compute(
                size, decode_input, body, request.scope.get("token_meter")
            )
            if protocol == "responses":
                _response_options(native_body, request.scope)
            size, previous_id, conversation = await _expand_input(
                request.scope, native_body, size, previous_id
            )
        # Conversation expansion can add a full history to a tiny wire request.
        native, view = await sized_compute(
            None if conversation else size,
            _native_payload,
            native_body,
            protocol,
            request.headers.get("anthropic-version"),
            conversation,
            size,
            previous_id,
        )
    except HTTPException as exc:
        return failure(exc.status_code, exc.detail)
    except content_files.FileProblem:
        raise
    except (
        KeyError,
        AttributeError,
        IndexError,
        ValueError,
        TypeError,
        RecursionError,
    ):
        code = (
            "invalid_token_count_request"
            if protocol in registry.COUNT_PATHS.values()
            else "invalid_native_request"
        )
        return failure(400, code)
    request.scope["native_request"] = native
    return view


def _native_payload(
    body: dict[str, Any] | str | bytes | bytearray,
    protocol: str,
    version: str | None,
    conversation: "Conversation|None",
    size: int,
    previous_id: str | None,
) -> tuple[registry.Native, dict[str, Any]]:
    if conversation:
        if not isinstance(body, dict):
            raise ValueError
        size = conversation.expand(body)
    native, view = registry.parse(
        body, protocol, version, conversation=conversation, previous_id=previous_id
    )
    payload = validate_payload(
        view,
        size,
        decision=False,
        allow_tools=True,
        tool_history=native.protocol == "responses",
    )
    if conversation or previous_id:
        from protocols.history import validate_tool_history

        validate_tool_history(view["messages"])
    return native, payload


def parse(
    body: bytes | bytearray | str,
    decision: bool = False,
    allow_tools: bool = False,
    *,
    meter: "Meter|None" = None,
    scope: "Scope|None" = None,
) -> dict[str, Any]:
    if len(body) > INPUT_LIMIT and (decision or len(body) > content_files.WIRE_LIMIT):
        raise OverflowError
    data = json.loads(body, object_pairs_hook=unique_object)
    if len(body) > INPUT_LIMIT and not (
        isinstance(data, dict)
        and isinstance(data.get("messages"), list)
        and any(
            isinstance(m, dict) and isinstance(m.get("content"), list)
            for m in data["messages"]
        )
    ):
        raise OverflowError
    if meter and isinstance(data, dict):
        _restore_chat(data, meter, scope)
    return validate_payload(data, len(body), decision, allow_tools)


def _restore_chat(data: dict[str, Any], meter: "Meter", scope: "Scope|None") -> None:
    from inference.compaction import restore

    restore(data.get("messages"), meter)
    if scope is not None and "context_management" in data:
        from inference.auto_compaction import options

        options(data, scope)
    save = data.pop("store", False)
    if type(save) is not bool:
        raise ValueError
    if save:
        if scope is None:
            raise ValueError
        from storage.stored_chats import capture

        scope["chat_snapshot"] = capture(data)


def _validate_decision(data: dict[str, Any]) -> None:
    questions = data.get("questions")
    if (
        not isinstance(data.get("state"), (str, dict, list))
        or not isinstance(questions, dict)
        or not questions
        or any(
            not isinstance(q, dict) or q.get("type") not in QUESTION_TYPES
            for q in questions.values()
        )
    ):
        raise ValueError


def _validate_routing(data: dict[str, Any]) -> None:
    if "task_id" in data and (
        not isinstance(data["task_id"], str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}", data["task_id"])
    ):
        raise ValueError
    if "routing_task" in data:
        task = data["routing_task"]
        if not isinstance(task, str) or not task.strip() or len(task) > TASK_LIMIT:
            raise ValueError
    if "reasoning_effort" in data and (
        not isinstance(data["reasoning_effort"], str)
        or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", data["reasoning_effort"])
    ):
        raise ValueError


def _validate_sampling(data: dict[str, Any]) -> None:
    for key in ("temperature", "top_p", "frequency_penalty", "presence_penalty"):
        if key in data and type(data[key]) not in (int, float):
            raise ValueError
    if "seed" in data and type(data["seed"]) is not int:
        raise ValueError
    if "stop" in data:
        stop = data["stop"]
        if not isinstance(stop, str) and (
            not isinstance(stop, list)
            or not stop
            or not all(isinstance(s, str) for s in stop)
        ):
            raise ValueError
    if type(data.get("stream", False)) is not bool:
        raise ValueError


def _tool_message(message: dict[str, Any]) -> bool:
    if message.get("role") == "tool":
        if set(message) != {"role", "content", "tool_call_id"} or not all(
            isinstance(v, str) for v in message.values()
        ):
            raise ValueError
        return True
    if message.get("role") == "assistant" and "tool_calls" in message:
        calls = message["tool_calls"]
        if message.get("content") is None:
            message["content"] = ""
        if (
            not isinstance(calls, list)
            or not calls
            or not isinstance(message["content"], str)
            or message.keys() - {"role", "content", "tool_calls"}
        ):
            raise ValueError
        return True
    return False


def _validate_messages(messages: object, *, allow_tools: bool) -> None:
    if not isinstance(messages, list) or not messages or len(messages) > MAX_MESSAGES:
        raise ValueError
    for message in messages:
        if allow_tools and isinstance(message, dict) and _tool_message(message):
            continue
        if not isinstance(message, dict) or message.get("role") not in ROLES:
            raise ValueError
        if "name" in message and not isinstance(message["name"], str):
            raise ValueError
        if not isinstance(message.get("content"), (str, list)) or message.keys() - {
            "role",
            "content",
            "name",
        }:
            raise ValueError


def validate_payload(
    data: object,
    size: int,
    decision: bool,
    allow_tools: bool,
    *,
    tool_history: bool = False,
) -> dict[str, Any]:
    tools = allow_tools and not decision and isinstance(data, dict) and "tools" in data
    fields = FIELDS | claude_messages.TOOL_FIELDS if tools else FIELDS
    if (
        not isinstance(data, dict)
        or data.keys() - (DECISION_FIELDS if decision else fields)
        or not isinstance(data.get("model"), str)
    ):
        raise ValueError
    if tools and (not isinstance(data["tools"], list) or not data["tools"]):
        raise ValueError
    if decision:
        _validate_decision(data)
    else:
        _validate_routing(data)
        _validate_sampling(data)
        _validate_messages(data.get("messages"), allow_tools=tools or tool_history)
        content_files.validate(data, size)
        if "web_search_options" in data and not searxng.valid(
            data["web_search_options"]
        ):
            raise ValueError
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    return data


def denied_feature(data: "dict[str, Any]", flags: dict[str, bool]) -> str | None:
    return _disabled_feature(routing.requested(data), flags)


def image_output_blocks(
    member: str,
    data: dict[str, Any],
    flags: dict[str, bool],
    *,
    decision: bool,
    alias: "Alias|None",
) -> dict[str, str]:
    """Block implicit image output at delivery while allowing vision-to-text."""
    if decision or "image" in data.get("modalities", ()):
        return {}
    requested = image_inputs.requested({**data, "modalities": ["image"]})
    reason = _disabled_feature(requested, flags, alias)
    return {member: reason} if reason else {}


def _disabled_feature(
    requested: dict[str, bool], flags: dict[str, bool], alias: "Alias | None" = None
) -> str | None:
    return next(
        (
            name + "_disabled"
            for name, used in requested.items()
            if used
            and (not flags[name] or (alias is not None and not getattr(alias, name)))
        ),
        None,
    )
