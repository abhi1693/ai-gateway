"""Portable Responses items for storage and cross-provider continuation."""

import secrets

from fastapi import HTTPException


def check(condition):
    if not condition:
        raise HTTPException(400, "invalid_conversation_request")


PREFIXES = {"message": "msg_", "function_call": "fc_", "function_call_output": "fco_"}


def block(part, role, replay):
    check(isinstance(part, dict))
    kind = part.get("type")
    if replay and role == "user" and kind == "input_image":
        check(isinstance(part.get("image_url"), str))
        return {k: part[k] for k in ("type", "image_url", "detail") if k in part}
    if role == "assistant" and kind == "refusal":
        text = part.get("refusal")
        check(isinstance(text, str))
        if not replay:
            return {"type": "refusal", "refusal": text}
    else:
        text = part.get("text")
        check(kind in ("input_text", "output_text") and isinstance(text, str))
    if role == "assistant":
        return {"type": "output_text", "text": text, "annotations": []}
    return {"type": "input_text", "text": text}


def normalize(data, *, generated=False, replay=False):
    check(isinstance(data, dict))
    kind = data.get("type", "message")
    if kind == "message":
        check(
            replay
            or generated
            or not data.keys() - {"role", "content", "type", "status"}
        )
        role = data.get("role")
        check(
            role in ("user", "assistant", "system", "developer")
            and (not generated or role == "assistant")
        )
        content = data.get("content")
        if isinstance(content, str):
            content = [{"type": "input_text", "text": content}]
        check(isinstance(content, list) and content)
        fields = {
            "role": role,
            "content": [block(part, role, replay) for part in content],
        }
    else:
        check(
            kind in ("function_call", "function_call_output")
            and (not generated or kind == "function_call")
        )
        names = (
            ("call_id", "arguments", "name")
            if kind == "function_call"
            else ("call_id", "output")
        )
        check(all(isinstance(data.get(k), str) for k in names))
        fields = {k: data[k] for k in names}
        check(data["call_id"].strip())
    return {"type": kind, **fields}


def item(data, *, generated=False):
    fields = normalize(data, generated=generated)
    prefix = PREFIXES[fields["type"]]
    return {
        "id": prefix + secrets.token_hex(16),
        "status": "completed",
        **fields,
    }


def items(values):
    check(isinstance(values, list) and 1 <= len(values) <= 20)
    return [item(x) for x in values]


def history(value):
    return normalize(value, replay=True)


def generated_items(output, *, replay=False):
    return [
        normalize(x, generated=True, replay=True) if replay else item(x, generated=True)
        for x in output
        if x.get("type") in ("message", "function_call")
    ]


def validate_tool_history(messages):
    """Require one result per call in each assistant turn, in any order."""
    pending = set()
    for message in messages:
        if message["role"] == "tool":
            key = message["tool_call_id"]
            if key not in pending:
                raise HTTPException(400, "invalid_tool_history")
            pending.remove(key)
        elif pending:
            raise HTTPException(400, "invalid_tool_history")
        elif calls := message.get("tool_calls"):
            pending = {call["id"] for call in calls}
            if len(pending) != len(calls) or any(not key.strip() for key in pending):
                raise HTTPException(400, "invalid_tool_history")
    if pending:
        raise HTTPException(400, "invalid_tool_history")
