"""OpenAI-compatible vector requests and bounded, validated responses."""

import base64
import json
import math
import struct
from typing import TYPE_CHECKING, Any, NamedTuple, TypeGuard

import httpx
from concurrency.async_work import compute, decode, json_response
from fastapi import Response
from observability.usage import valid_count
from protocols.contracts import unique_object
from providers.transport import bounded

if TYPE_CHECKING:
    from model_registry.resolve import Binding
    from models.discovery import RequestProfile
    from providers.upstream import ProviderCall

PATH = "/v1/embeddings"
FIELDS = {"model", "input", "dimensions", "encoding_format", "user"}


class EmbeddingPlan(NamedTuple):
    """Routing sees only input bounds and the requested vector size."""

    total: int
    longest: int
    dimensions: int | None
    token_ids: bool

    def supported(self, binding: "Binding | None", model: str) -> bool:
        if self.dimensions is None or not binding:
            return True
        contract = binding.resolve(model)
        return (
            not contract
            or contract.dimensions is None
            or self.dimensions <= contract.dimensions
        )


def _tokens(value: object) -> TypeGuard[list[int]]:
    return (
        isinstance(value, list)
        and 0 < len(value) <= 8192
        and all(type(n) is int and 0 <= n < 2**31 for n in value)
    )


def items(value: object) -> list[str | list[int]]:
    if isinstance(value, str) or _tokens(value):
        return [value]
    if (
        isinstance(value, list)
        and 0 < len(value) <= 2048
        and (all(isinstance(v, str) for v in value) or all(_tokens(v) for v in value))
    ):
        return value
    raise ValueError


def parse(raw: bytes | bytearray | str) -> tuple[dict[str, Any], dict[str, Any]]:
    data = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(data, dict) or data.keys() - FIELDS:
        raise ValueError
    model = data.get("model")
    if (
        not isinstance(model, str)
        or not model
        or len(model) > 512
        or not model.isprintable()
    ):
        raise ValueError
    if data.get("encoding_format", "float") not in ("float", "base64"):
        raise ValueError
    if "user" in data and (
        not isinstance(data["user"], str) or not data["user"].isprintable()
    ):
        raise ValueError
    dim = data.get("dimensions", 1)
    if type(dim) is not int or not 1 <= dim <= 65536:
        raise ValueError
    batch = items(data.get("input"))
    if not all(batch):
        raise ValueError
    # UTF-8 bytes provide a conservative input reservation for text.
    sizes = [len(v.encode()) if isinstance(v, str) else len(v) for v in batch]
    token_ids = not isinstance(batch[0], str)
    if token_ids and sum(sizes) > 300000:
        raise ValueError
    plan = EmbeddingPlan(sum(sizes), max(sizes), data.get("dimensions"), token_ids)
    return data, {"model": model, "messages": [], "_embedding": plan}


def _vector_size(vector: object, encoding: str) -> int:
    if encoding == "base64":
        if not isinstance(vector, str) or not vector.isascii():
            raise ValueError
        raw = base64.b64decode(vector, validate=True)
        if (
            not raw
            or len(raw) % 4
            or not all(math.isfinite(n) for (n,) in struct.iter_unpack("<f", raw))
        ):
            raise ValueError
        return len(raw) // 4
    if (
        not isinstance(vector, list)
        or not vector
        or not all(type(n) in (int, float) and math.isfinite(n) for n in vector)
    ):
        raise ValueError
    return len(vector)


def _row_index(row: object, result: list[dict[str, Any] | None]) -> int:
    if not isinstance(row, dict) or row.get("object") != "embedding":
        raise ValueError
    index = row.get("index")
    if (
        type(index) is not int
        or not 0 <= index < len(result)
        or result[index] is not None
    ):
        raise ValueError
    return index


def validate(body: object, data: dict[str, Any], model: str) -> dict[str, Any]:
    if not isinstance(body, dict) or body.get("error") or body.get("object") != "list":
        raise ValueError
    rows = body.get("data")
    if not isinstance(rows, list) or len(rows) != len(items(data["input"])):
        raise ValueError
    result: list[dict[str, Any] | None] = [None] * len(rows)
    dim = data.get("dimensions")
    for row in rows:
        index = _row_index(row, result)
        vector = row.get("embedding")
        encoding = data.get("encoding_format", "float")
        if encoding == "base64" and isinstance(vector, list):
            size = _vector_size(vector, "float")
            vector = base64.b64encode(struct.pack(f"<{size}f", *vector)).decode("ascii")
        else:
            size = _vector_size(vector, encoding)
        if dim is not None and size != dim:
            raise ValueError
        dim = size
        result[index] = {"object": "embedding", "index": index, "embedding": vector}
    usage = body.get("usage")
    if (
        not isinstance(usage, dict)
        or not valid_count(usage.get("prompt_tokens"))
        or usage.get("total_tokens") != usage["prompt_tokens"]
        or not valid_count(usage.get("total_tokens"))
    ):
        raise ValueError
    return {
        "object": "list",
        "data": result,
        "model": model,
        "usage": {k: usage[k] for k in ("prompt_tokens", "total_tokens")},
    }


async def receive(
    upstream: httpx.Response, mime: str, data: dict[str, Any], call: "ProviderCall"
) -> Response:
    if mime != "application/json":
        raise ValueError
    raw = b"".join([part async for part in bounded(upstream, limit=64 * 1024**2)])
    body = await decode(raw, object_pairs_hook=unique_object)
    meter = call.meter
    from protocols.chat_output import capture_usage

    if call.embedding:
        if not isinstance(body, dict) or body.get("error"):
            raise ValueError
        data = call.embedding.original
        body = await compute(call.embedding.adapter.embedding_response, body)
    capture_usage(body, meter)
    model = call.run.report["requested"] if call.run else call.model
    result = await compute(validate, body, data, model)
    if meter:
        meter.stats.update(completion_tokens=0)
        meter.observation.completed()
    return await json_response(result, size=len(raw))


def profile() -> "RequestProfile":
    from models.discovery import RequestProfile

    return RequestProfile(
        ("model", "input", "dimensions", "encoding_format", "user"),
        (),
        False,
        False,
        (),
        (),
        ("text",),
        ("embedding",),
        (),
        (),
        (),
        None,
        (),
    )
