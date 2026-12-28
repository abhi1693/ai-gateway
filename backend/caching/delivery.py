"""Capture only normalized text choices and create a new envelope for each replay."""

from __future__ import annotations

import hmac
import json
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from concurrency.async_work import compute, encode, json_response
from inference import execution, policies
from inference.routing import Candidate
from protocols.chat_output import Stream, metadata
from starlette.responses import Response
from starlette.types import Scope

from .store import Origin, Record

ZERO = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
DONE = b"data: [DONE]\n\n"


def clean(choices: list[dict[str, Any]], stream: bool) -> list[dict[str, Any]]:
    selected = []
    part = "delta" if stream else "message"
    for item in choices:
        value = item[part]
        if (
            type(item["index"]) is not int
            or item["index"] < 0
            or (
                value.get("content") is not None
                and not isinstance(value["content"], str)
            )
            or value.get("refusal")
            or value.get("annotations")
            or value.keys() - {"role", "content", "refusal", "annotations"}
        ):
            raise ValueError("ineligible_content")
        selected.append(
            {
                "index": item["index"],
                "finish_reason": item["finish_reason"],
                part: {k: value[k] for k in ("role", "content") if k in value},
            }
        )
    return selected


def pack(
    answer: dict[str, Any],
    key: str,
    generation: int,
    secret: str,
    origin: Origin | None = None,
    playground_author: str | None = None,
) -> Record:
    raw = json.dumps(
        answer, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    signature = hmac.digest(
        secret.encode(), f"answer:1:{key}:{generation}:".encode() + raw, "sha256"
    )
    return Record(signature + raw, generation, origin, playground_author)


def unpack(record: Record, key: str, secret: str) -> tuple[dict[str, Any], Candidate]:
    signature, raw = record.payload[:32], record.payload[32:]
    expected = hmac.digest(
        secret.encode(), f"answer:1:{key}:{record.generation}:".encode() + raw, "sha256"
    )
    if not hmac.compare_digest(signature, expected):
        raise ValueError("invalid_cache_record")
    result = json.loads(raw)
    if result["version"] != 1:
        raise ValueError("invalid_cache_version")
    return result, Candidate.model_validate(result["route"])


@dataclass(slots=True)
class Capture:
    stream: bool
    limit: int
    size: int = 0
    frames: list[list[dict[str, Any]]] = field(default_factory=list)
    done: bool = False
    rejected: bool = False

    def feed(self, body: bytes, reserve: Callable[[int], bool]) -> None:
        if self.rejected or not body:
            return
        if body == DONE:
            self.done = True
            return
        try:
            if self.done or len(self.frames) >= 8192:
                raise ValueError
            obj = json.loads(body.removeprefix(b"data: ") if self.stream else body)
            choices = clean(obj["choices"], self.stream)
            if choices:
                amount = len(
                    json.dumps(
                        choices, separators=(",", ":"), ensure_ascii=False
                    ).encode()
                )
                self.size += amount
                if self.size > self.limit or not reserve(amount):
                    raise ValueError
                self.frames.append(choices)
            if not self.stream:
                self.done = True
        except (KeyError, ValueError, AttributeError, TypeError, RecursionError):
            self.rejected = True
            self.frames.clear()

    def _stream_choices(self) -> list[dict[str, Any]]:
        parts: dict[int, list[str]] = {}
        finished = set()
        for frame in self.frames:
            for item in frame:
                i = item["index"]
                if i in finished or item["finish_reason"] not in (None, "stop"):
                    return []
                parts.setdefault(i, []).append(item["delta"].get("content") or "")
                if item["finish_reason"] == "stop":
                    finished.add(i)
        if finished != parts.keys():
            return []
        return [
            {"message": {"content": "".join(values)}, "finish_reason": "stop"}
            for values in parts.values()
        ]

    def valid(self, run: execution.Execution, schema: dict[str, Any] | None) -> bool:
        if self.rejected or not self.done or not self.frames:
            return False
        choices = self._stream_choices() if self.stream else self.frames[0]
        schemas = list(run.schemas)
        if schema is not None:
            schemas.append(policies.validator(run.alias, schema))
        return not execution.invalid(
            {"choices": choices},
            schemas,
            False,
            run.json_object,
            run.alias.checks if run.alias else (),
            run.messages,
        )


async def replay(
    answer: dict[str, Any],
    run: execution.Execution,
    scope: Scope,
    stack: AsyncExitStack,
    include_usage: bool,
) -> Response:
    meta = metadata(run.report["requested"] if run.alias else answer["route"]["model"])
    if run.timeline.streaming:

        async def events() -> AsyncGenerator[str, None]:
            head = {**meta, "object": "chat.completion.chunk"}
            for frame in answer["frames"]:
                data = await encode(
                    {**head, "choices": frame}, len(str(frame)), allow_nan=False
                )
                yield "data: " + data + "\n\n"
            if include_usage:
                yield (
                    "data: "
                    + json.dumps({**head, "choices": [], "usage": ZERO})
                    + "\n\n"
                )
            yield DONE.decode()

        return Stream(events(), stack)

    body = {
        **meta,
        "object": "chat.completion",
        "choices": answer["frames"][0],
        "usage": ZERO,
    }
    delivery = scope.get("delivery")
    if delivery and delivery.prompt is not None:
        body["input_messages"] = delivery.prompt
    return await json_response(
        body,
        size=await compute(lambda: len(str(body))),
        headers={"Cache-Control": "no-store"},
    )
