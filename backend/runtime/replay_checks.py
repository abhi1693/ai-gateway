"""Apply the same case-level acceptance criteria to a route and a direct baseline."""

from contracts import Issue, compile_schema, document
from policies import canonical, generation_schema


def compile_checks(request):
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


def accepted(body, case, schemas):
    try:
        if (
            "error" in body
            or body.get("routing", {}).get("outcome", "completed") != "completed"
        ):
            return False
        (choice,) = body["choices"]
        searches = body.get("web_search_calls")
        content = choice["message"]["content"]
        if (
            choice.get("finish_reason") != "stop"
            or choice["message"].get("refusal")
            or not isinstance(content, str)
            or not content.strip()
            or (case.require_search and (type(searches) is not int or searches <= 0))
            or not all(fragment in content for fragment in case.contains)
        ):
            return False
        obj = (case.request.get("response_format") or {}).get("type") == "json_object"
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
    except (
        AttributeError,
        TypeError,
        ValueError,
        KeyError,
        ArithmeticError,
        RecursionError,
    ):
        return False
