"""Bounded classification requests and OpenAI-compatible moderation results."""

import json
import re
import uuid
from typing import TYPE_CHECKING, Any

import content_files
from contracts import unique_object

if TYPE_CHECKING:
    from models.discovery import RequestProfile
    from upstream import ProviderCall

PATH = "/v1/moderations"


def parse(raw: bytes | bytearray | str) -> dict[str, Any]:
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


def outbound(data: dict[str, Any]) -> dict[str, Any]:
    inputs = [m["content"] for m in data["messages"]]
    return {
        "model": data["model"],
        "input": inputs if data["_moderation"] == "batch" else inputs[0],
    }


def result(row: object) -> dict[str, Any]:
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


def normalize(
    body: dict[str, Any], data: dict[str, Any], call: "ProviderCall"
) -> dict[str, Any]:
    items = data["input"]
    count = len(items) if isinstance(items, list) and isinstance(items[0], str) else 1
    rows = body.get("results")
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError
    return {
        "id": "modr-" + uuid.uuid4().hex,
        "model": call.public_model,
        "results": [result(r) for r in rows],
    }


def profile(inputs: tuple[str, ...]) -> "RequestProfile":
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
