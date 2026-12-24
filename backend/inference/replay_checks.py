"""Apply the same case-level acceptance criteria to an alias and a direct baseline."""

from typing import TYPE_CHECKING, Any

from inference.policies import canonical, generation_schema
from media.content_files import read_url, size_of
from protocols.contracts import Issue, LocalValidator, compile_schema, document

if TYPE_CHECKING:
    from inference.evaluation import Trial


def compile_checks(request: dict[str, Any]) -> list[LocalValidator]:
    fmt = request.get("response_format", {"type": "text"})
    if not isinstance(fmt, dict) or fmt.get("type") not in (
        "text",
        "json_object",
        "json_schema",
    ):
        raise Issue("response_format", ("response_format",), "invalid_format")
    schemas = []
    if fmt.get("type") == "json_schema":
        schemas.append(compile_schema(generation_schema(fmt)))
    if "validation_schema" in request:
        schemas.append(compile_schema(request["validation_schema"]))
    return schemas


def _valid_images(images: object) -> bool:
    if not isinstance(images, list) or not images:
        return False
    for image in images:
        if image["type"] != "image_url":
            return False
        _, encoded = read_url(image["image_url"]["url"], "image")
        size_of(encoded)
    return True


def _valid_content(
    content: object, case: "Trial", schemas: list[LocalValidator], obj: bool
) -> bool:
    if (
        not isinstance(content, str)
        or not content.strip()
        or not all(fragment in content for fragment in case.contains)
    ):
        return False
    if schemas or obj or case.expected_json is not None:
        value = document(content)
        if obj and not isinstance(value, dict):
            return False
        if case.expected_json is not None and canonical(value) != canonical(
            case.expected_json
        ):
            return False
        return all(schema.is_valid(value) for schema in schemas)
    return True


def accepted(
    body: dict[str, Any], case: "Trial", schemas: list[LocalValidator]
) -> bool:
    try:
        if (
            "error" in body
            or body.get("routing", {}).get("outcome", "completed") != "completed"
        ):
            return False
        (choice,) = body["choices"]
        searches = body.get("web_search_calls")
        content = choice["message"].get("content")
        if (
            choice.get("finish_reason") != "stop"
            or choice["message"].get("refusal")
            or (case.require_search and (type(searches) is not int or searches <= 0))
        ):
            return False
        obj = (case.request.get("response_format") or {}).get("type") == "json_object"
        if "image" in case.request.get("modalities", []):
            if not _valid_images(choice["message"].get("images")):
                return False
            # The router already decoded and checked these images. Delivery
            # can be measured here. Visual correctness needs separate review.
            if not (case.contains or schemas or obj or case.expected_json is not None):
                return True
        return _valid_content(content, case, schemas, obj)
    except (
        AttributeError,
        TypeError,
        ValueError,
        KeyError,
        ArithmeticError,
        RecursionError,
    ):
        return False
