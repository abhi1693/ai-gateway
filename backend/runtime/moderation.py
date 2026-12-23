"""Bounded classification requests and OpenAI-compatible moderation results."""

import json
import re
import uuid

import content_files
from async_work import compute, json_response
from contracts import unique_object
from providers.transport import bounded

PATH = "/v1/moderations"


def parse(raw):
    body = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(body, dict) or set(body) != {"model", "input"}:
        raise content_files.FileProblem("invalid_moderation")
    model, items = body["model"], body["input"]
    if (
        not isinstance(model, str)
        or not model.strip()
        or len(model) > 512
        or not model.isprintable()
    ):
        raise ValueError
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list) or not 1 <= len(items) <= 128:
        raise content_files.FileProblem("invalid_moderation")
    batch = isinstance(items[0], str)
    for item in items:
        if batch:
            if isinstance(item, str) and item.strip():
                continue
        elif isinstance(item, dict):
            if (
                item.get("type") == "text"
                and set(item) == {"type", "text"}
                and isinstance(item["text"], str)
                and item["text"].strip()
            ):
                continue
            if (
                item.get("type") == "image_url"
                and isinstance(item.get("image_url"), dict)
                and set(item["image_url"]) == {"url"}
            ):
                continue
        raise content_files.FileProblem("invalid_moderation")
    data = {
        "model": model,
        "messages": [
            {"role": "user", "content": item} for item in (items if batch else [items])
        ],
        "_moderation": "batch"
        if batch and isinstance(body["input"], list)
        else "single",
    }
    content_files.validate(data, len(raw))
    return data


def outbound(data):
    inputs = [m["content"] for m in data["messages"]]
    return {
        "model": data["model"],
        "input": inputs if data["_moderation"] == "batch" else inputs[0],
    }


def result(row):
    if not isinstance(row, dict):
        raise TypeError
    labels = row.get("categories")
    scores = row.get("category_scores")
    if (
        not isinstance(labels, dict)
        or not labels
        or not isinstance(scores, dict)
        or labels.keys() != scores.keys()
    ):
        raise ValueError
    for name, flag in labels.items():
        score = scores[name]
        if (
            not re.fullmatch(r"[a-zA-Z0-9_/-]{1,96}", name)
            or type(flag) is not bool
            or type(score) not in (int, float)
            or not 0 <= score <= 1
        ):
            raise ValueError
    flagged = row.get("flagged", any(labels.values()))
    if type(flagged) is not bool:
        raise ValueError
    clean = {"flagged": flagged, "categories": labels, "category_scores": scores}
    if "category_applied_input_types" in row:
        types = row["category_applied_input_types"]
        if (
            not isinstance(types, dict)
            or not types.keys() <= labels.keys()
            or not all(
                isinstance(v, list) and all(t in ("text", "image") for t in v)
                for v in types.values()
            )
        ):
            raise ValueError
        clean["category_applied_input_types"] = types
    return clean


def normalize(raw, count, model):
    body = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(body, dict) or body.get("error"):
        raise ValueError
    rows = body.get("results")
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError
    return {
        "id": "modr-" + uuid.uuid4().hex,
        "model": model,
        "results": [result(r) for r in rows],
    }, body.get("usage")


async def receive(upstream, mime, data, call):
    from chat_output import capture_usage

    if mime != "application/json":
        raise ValueError
    items = data["input"]
    count = len(items) if isinstance(items, list) and isinstance(items[0], str) else 1
    raw = b"".join([part async for part in bounded(upstream)])
    body, usage = await compute(normalize, raw, count, call.public_model)
    if call.meter:
        if usage is not None:
            capture_usage({"usage": usage}, call.meter)
        call.meter.observation.completed()
    return await json_response(
        body, headers={"Cache-Control": "no-store"}, size=len(raw)
    )


def profile(inputs):
    from models.discovery import RequestProfile

    return RequestProfile(
        ("model", "input"),
        (),
        False,
        False,
        (),
        (),
        inputs,
        ("scores",),
        (),
        (),
        (),
        None,
        (),
    )
