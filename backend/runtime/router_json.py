"""Pure JSON helpers for isolated interpreters. Keep application imports out."""

import json


def loads(raw, **options):
    value = json.loads(raw, **options)

    # Bound nesting before transferring data out of an isolated worker. A
    # document can fit the wire limit and exceed the serializer's stack.
    def check(item, depth):
        if depth > 128:
            raise ValueError("JSON nesting limit exceeded")
        for child in item.values() if isinstance(item, dict) else item:
            if isinstance(child, (dict, list)):
                check(child, depth + 1)

    if isinstance(value, (dict, list)):
        check(value, 1)
    return value


def unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def render(data):
    # Starlette's JSONResponse wire format. Reject non-finite values.
    return json.dumps(
        data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")
