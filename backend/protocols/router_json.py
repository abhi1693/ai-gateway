"""Pure JSON helpers for isolated interpreters. Keep application imports out."""

import json
from collections.abc import Callable
from typing import Any, TypedDict, Unpack


class DecodeOptions(TypedDict, total=False):
    object_pairs_hook: Callable[[list[tuple[str, Any]]], object]
    parse_float: Callable[[str], object]


def _check_depth(item: dict[str, object] | list[object], depth: int) -> None:
    if depth > 128:
        raise ValueError("JSON nesting limit exceeded")
    for child in item.values() if isinstance(item, dict) else item:
        if isinstance(child, (dict, list)):
            _check_depth(child, depth + 1)


def loads(raw: str | bytes | bytearray, **options: Unpack[DecodeOptions]) -> Any:
    value = json.loads(raw, **options)

    # Bound nesting before transferring data out of an isolated worker. A
    # document can fit the wire limit and exceed the serializer's stack.
    if isinstance(value, (dict, list)):
        _check_depth(value, 1)
    return value


def unique_object[T](pairs: list[tuple[str, T]]) -> dict[str, T]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def render(data: object) -> bytes:
    # Starlette's JSONResponse wire format. Reject non-finite values.
    return json.dumps(
        data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")
