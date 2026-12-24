"""Bounded classification requests and OpenAI-compatible moderation results."""

import json
import re
import uuid
from typing import TYPE_CHECKING, Any

from media import content_files
from protocols.contracts import unique_object

if TYPE_CHECKING:
    from models.discovery import RequestProfile
    from providers.upstream import ProviderCall

PATH = "/v1/moderations"


def _valid_item(item: object, *, batch: bool) -> bool:
    if batch:
        return isinstance(item, str) and bool(item.strip())
    if not isinstance(item, dict):
        return False
    if item.get("type") == "text":
        text = item.get("text")
        return (
            set(item) == {"type", "text"}
            and isinstance(text, str)
            and bool(text.strip())
        )
    image = item.get("image_url")
    return (
        item.get("type") == "image_url"
        and isinstance(image, dict)
        and set(image) == {"url"}
    )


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
    if not all(_valid_item(item, batch=batch) for item in items):
        raise content_files.FileProblem("invalid_moderation")
    data = {
        "model": model,
        "messages": [
            {"role": "user", "content": item} for item in (items if batch else [items])
        ],
        "_moderation": (
            "batch" if batch and isinstance(body["input"], list) else "single"
        ),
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
            or any(name not in labels for name in types)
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
