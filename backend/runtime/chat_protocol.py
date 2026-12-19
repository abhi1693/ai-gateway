"""Parsing and error responses shared by discovery, preflight and execution."""

import asyncio
import json
import re

import codex_chat
import console
import policies
import routing
from catalog import model_id
from contracts import unique_object
from fastapi.responses import JSONResponse

MAX_MESSAGES = 1024
TASK_LIMIT = 2048
QUESTION_TYPES = {"choice", "score", "noul"}
ROLES = ("user", "assistant", "developer", "system")
INPUT_LIMIT = 1024 * 1024
FIELDS = {
    *policies.LIMIT_FIELDS,
    "task_id",
    "validation_schema",
    "routing_task",
    "model",
    "provider",
    "pool",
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
}


def qualified_model(route, model):
    prefix = route if route.startswith("pool/") else "provider/" + route
    return f"{prefix}/{model}"


def chat_target(data, headers):
    """Strip router-only fields before policy checks and upstream translation."""
    model = data["model"]
    targets = headers.getlist("x-ai-provider")
    for kind in ("provider", "pool"):
        if kind in data:
            name = data.pop(kind)
            if not isinstance(name, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,48}", name
            ):
                raise ValueError
            targets.append(name if kind == "provider" else "pool/" + name)
    if len(targets) > 1:
        raise ValueError
    if model.startswith(("provider/", "pool/")):
        kind, name, raw = model.split("/", 2)
        route = name if kind == "provider" else "pool/" + name
        if targets and targets[0] != route:
            raise ValueError
        targets = [route]
        model = raw
    if not targets:
        return None
    if not re.fullmatch(r"(?:pool/)?[A-Za-z0-9_-]{1,48}", targets[0]):
        raise ValueError
    data["model"] = model_id(model)
    return targets[0]


def failure(status, code, retry_after=None):
    console.annotate(error=code)
    # A validation rejection or interrupted transport may already have incurred
    # usage. An SDK retry must never silently replay the entire route.
    headers = {"Cache-Control": "no-store", "X-Should-Retry": "false"}
    if status == 429 or retry_after:
        headers["Retry-After"] = str(min(31536000, max(1, retry_after or 1)))
    message = codex_chat.ERROR_MESSAGES.get(code, code.replace("_", " "))
    return JSONResponse(
        {"error": {"message": message, "type": code, "code": code}},
        status_code=status,
        headers=headers,
    )


def rejection(exc):
    wait = (exc.headers or {}).get("Retry-After")
    return failure(
        exc.status_code,
        "workspace_changed"
        if exc.status_code == 409
        and exc.detail
        not in {"duplicate_request", "execution_expired", "trace_not_completed"}
        else exc.detail,
        int(wait) if wait and wait.isdecimal() and len(wait) <= 10 else None,
    )


DECISION_FIELDS = {"model", "provider", "pool", "state", "questions"}


def decision_result(result, questions):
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


async def payload(request, decision=False):
    body = bytearray()
    async with asyncio.timeout(15):
        async for chunk in request.stream():
            if len(body) + len(chunk) > INPUT_LIMIT:
                raise OverflowError
            body.extend(chunk)
    data = json.loads(body, object_pairs_hook=unique_object)
    if (
        not isinstance(data, dict)
        or data.keys() - (DECISION_FIELDS if decision else FIELDS)
        or not isinstance(data.get("model"), str)
    ):
        raise ValueError
    if decision:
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
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        return data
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
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages or len(messages) > MAX_MESSAGES:
        raise ValueError
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ROLES:
            raise ValueError
        if "name" in message and not isinstance(message["name"], str):
            raise ValueError
        if not isinstance(message.get("content"), str) or message.keys() - {
            "role",
            "content",
            "name",
        }:
            raise ValueError
    if "web_search_options" in data and data["web_search_options"] != {}:
        raise ValueError
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    return data


def denied_feature(data, flags):
    requested = routing.requested(data)
    return next(
        (
            name + "_disabled"
            for name, used in requested.items()
            if used and not flags[name]
        ),
        None,
    )
