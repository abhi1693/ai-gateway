"""Bounded, local JSON Schema subset shared by enforcement and observations.

Resolve a small DAG before constructing a validator. No URI resolvers, schema
downloads, dynamic scopes, backtracking patterns or recursive evaluation.
"""

import json
import math
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from jsonschema import Draft202012Validator, SchemaError, ValidationError, validators
from jsonschema.protocols import Validator
from protocols.router_json import unique_object
from pydantic_core import SchemaError as PatternError
from pydantic_core import SchemaValidator, core_schema

SCHEMA_KEY = "$schema"

__all__ = [
    "Issue",
    "LocalValidator",
    "ValidationLimit",
    "compile_schema",
    "document",
    "pointer",
    "unique_object",
    "validate",
]

MAX_SCHEMA = 8192
MAX_OUTPUT = 65536
MAX_NODES = 256
MAX_EXPANDED_LITERALS = 32768
MAX_WORK = 100_000
MAX_DEPTH = 12
DIALECTS = {
    "http://json-schema.org/draft-07/schema",
    "https://json-schema.org/draft-07/schema",
    "https://json-schema.org/draft/2020-12/schema",
}
KEYWORDS = {
    "type",
    "description",
    "title",
    "enum",
    "const",
    "properties",
    "additionalProperties",
    "items",
    "required",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minProperties",
    "maxProperties",
    "format",
    "pattern",
    "anyOf",
    "oneOf",
    "allOf",
    "$ref",
    "default",
}
REF = re.compile(r"^#/(definitions|\$defs)/((?:[^~/\x00-\x1f]|~[01])+)$")


type JsonValue = (
    str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]
)
type Schema = dict[str, Any]
type Path = tuple[str | int, ...]
type References = tuple[Path, ...]
type PatternCheck = Callable[
    [Validator, str, object, Schema], Iterator[ValidationError]
]

# types-jsonschema leaves extend() untyped. Only override the pattern keyword.
_extend: Callable[[type[Validator], dict[str, PatternCheck]], type[Validator]] = (
    validators.extend
)


def pointer(parts: Iterable[object]) -> str:
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


class Issue(ValueError):
    def __init__(
        self, keyword: object, path: Iterable[object], code: str = "unsupported_keyword"
    ) -> None:
        super().__init__(code)
        self.detail = {"code": code, "keyword": str(keyword), "pointer": pointer(path)}


def _pattern(expr: str, path: Path) -> SchemaValidator:
    # Restrict to a portable subset of the Rust regex engine. Reject inline
    # options, backreferences, lookaround and engine-specific character classes.
    if (
        len(expr) > 256
        or not expr.isascii()
        or re.search(r"\(\?(?!:)|\\[A-Za-z0-9]|&&|~~|--", expr)
    ):
        raise Issue("pattern", path, "unsupported_pattern")
    try:
        return SchemaValidator(
            core_schema.str_schema(strict=True, pattern=expr, regex_engine="rust-regex")
        )
    except (PatternError, OverflowError, ValueError):
        raise Issue("pattern", path, "unsupported_pattern") from None


def _literal_size(value: object) -> int:
    return len(
        json.dumps(
            value, allow_nan=False, separators=(",", ":"), ensure_ascii=False
        ).encode()
    )


class ValidationLimit(ValueError):
    """The instance exceeds safe local measurement limits."""


def _array_work(
    schema: Mapping[str, Any], items: list[JsonValue], remaining: int
) -> int:
    if len(items) > remaining:
        raise ValidationLimit
    for item in items:
        remaining = _work(schema, item, remaining)
    return remaining


def _alternative_work(
    schema: Mapping[str, Any], instance: JsonValue, remaining: int
) -> int:
    for key in ("allOf", "anyOf", "oneOf"):
        for branch in schema.get(key, ()):
            remaining = _work(branch, instance, remaining)
    return remaining


def _work(schema: Mapping[str, Any], instance: JsonValue, remaining: int) -> int:
    # A small schema can apply hundreds of checks to every item of a large
    # array. Bound the cross product before jsonschema constructs error trees.
    props = schema.get("properties", {})
    remaining -= (
        1 + len(props) + len(schema.get("required", ())) + len(schema.get("enum", ()))
    )
    if remaining < 0:
        raise ValidationLimit
    remaining = _alternative_work(schema, instance, remaining)
    if isinstance(instance, dict):
        for name, child in props.items():
            if name in instance:
                remaining = _work(child, instance[name], remaining)
    if isinstance(instance, list) and "items" in schema:
        remaining = _array_work(schema["items"], instance, remaining)
    return remaining


class LocalValidator:
    def __init__(self, validator: Validator) -> None:
        self.validator = validator

    def is_valid(self, value: JsonValue) -> bool:
        schema = self.validator.schema
        if isinstance(schema, bool):
            raise Issue("schema", (), "invalid_schema")
        _work(schema, value, MAX_WORK)
        return bool(self.validator.is_valid(value))


def _check_schema(node: Schema, path: Path) -> None:
    try:
        Draft202012Validator.check_schema(node)
    except SchemaError as exc:
        parts = (*path, *exc.absolute_path)
        raise Issue(parts[-1] if parts else "schema", parts, "invalid_schema") from None


class _SchemaExpander:
    """Share limits and compiled patterns across all branches of one schema."""

    def __init__(self, schema: Schema, dialect: str) -> None:
        self.schema = schema
        self.dialect = dialect
        self.nodes = 0
        self.size = 0
        self.patterns: dict[str, SchemaValidator] = {}

    def expand(self) -> Schema:
        expanded = self.walk(self.schema)
        if self.size > MAX_EXPANDED_LITERALS:
            raise Issue("schema", (), "schema_too_complex")
        _check_schema(expanded, ())
        return expanded

    def walk(
        self, node: object, path: Path = (), parents: References = (), depth: int = 0
    ) -> Schema:
        self.nodes += 1
        node = self._check_limits(node, path, depth)
        result: Schema = {}
        ref = None
        for key, value in node.items():
            here = (*path, key)
            if self._root_keyword(path, key, value, here):
                continue
            if key not in KEYWORDS:
                raise Issue(key, here)
            if key == "$ref":
                ref = self._reference(node, here, parents, depth)
            else:
                result[key] = self._keyword(key, value, here, parents, depth)
        if ref is not None:
            return {"allOf": [ref, result]} if result else ref
        return result

    def _root_keyword(self, path: Path, key: str, value: object, here: Path) -> bool:
        if path:
            return False
        if key == SCHEMA_KEY:
            return True
        if key in ("definitions", "$defs"):
            self._definitions(key, value, here)
            return True
        return False

    def _check_limits(self, node: object, path: Path, depth: int) -> Schema:
        if (
            depth > MAX_DEPTH
            or self.nodes > MAX_NODES
            or self.size > MAX_EXPANDED_LITERALS
        ):
            raise Issue("schema", path, "schema_too_complex")
        if not isinstance(node, dict):
            raise Issue("schema", path, "invalid_schema")
        return node

    def _definitions(self, key: str, value: object, here: Path) -> None:
        if not isinstance(value, dict):
            raise Issue(key, here, "invalid_schema")
        # Validate unused definitions too, including cycles.
        for name, item in value.items():
            path = (*here, name)
            _check_schema(self.walk(item, path, (path,), 1), path)

    def _reference(
        self, node: Schema, here: Path, parents: References, depth: int
    ) -> Schema:
        key = "$ref"
        value = node[key]
        m = REF.fullmatch(value) if isinstance(value, str) else None
        if not m:
            raise Issue(key, here, "local_definitions_only")
        group, name = m.groups()
        name = name.replace("~1", "/").replace("~0", "~")
        defs = self.schema.get(group)
        if not isinstance(defs, dict) or name not in defs:
            raise Issue(key, here, "unresolved_reference")
        if (group, name) in parents:
            raise Issue(key, here, "recursive_reference")
        if "draft-07" in self.dialect and node.keys() - {
            "$ref",
            "title",
            "description",
        }:
            raise Issue(key, here, "ambiguous_reference")
        return self.walk(
            defs[name], (group, name), (*parents, (group, name)), depth + 1
        )

    def _keyword(
        self, key: str, value: object, here: Path, parents: References, depth: int
    ) -> object:
        if key == "properties":
            if not isinstance(value, dict):
                raise Issue(key, here, "invalid_schema")
            return {
                name: self.walk(child, (*here, name), parents, depth + 1)
                for name, child in value.items()
            }
        if key == "items":
            return self.walk(value, here, parents, depth + 1)
        if key in {"anyOf", "allOf", "oneOf"}:
            return self._alternatives(key, value, here, parents, depth)
        if key == "additionalProperties" and type(value) is not bool:
            raise Issue(key, here)
        if key == "pattern":
            self._remember_pattern(value, here)
        self.size += _literal_size(value)
        return value

    def _alternatives(
        self, key: str, value: object, here: Path, parents: References, depth: int
    ) -> list[Schema]:
        if not isinstance(value, list) or not 1 <= len(value) <= 8:
            raise Issue(key, here, "invalid_alternatives")
        return [
            self.walk(child, (*here, i), parents, depth + 1)
            for i, child in enumerate(value)
        ]

    def _remember_pattern(self, value: object, here: Path) -> None:
        if isinstance(value, str) and value in self.patterns:
            return
        if len(self.patterns) >= 16:
            raise Issue("pattern", here, "schema_too_complex")
        if not isinstance(value, str):
            raise Issue("pattern", here, "unsupported_pattern")
        self.patterns[value] = _pattern(value, here)


def compile_schema(schema: object) -> LocalValidator:
    """Return a local validator or a value-free error pointing at the schema."""
    if not isinstance(schema, dict):
        raise Issue("schema", (), "invalid_schema")
    try:
        length = _literal_size(schema)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise Issue("schema", (), "invalid_schema") from None
    if length > MAX_SCHEMA:
        raise Issue("schema", (), "schema_too_large")
    dialect = schema.get(SCHEMA_KEY, "https://json-schema.org/draft/2020-12/schema")
    if not isinstance(dialect, str) or dialect.removesuffix("#") not in DIALECTS:
        raise Issue(SCHEMA_KEY, (SCHEMA_KEY,), "unsupported_dialect")

    expander = _SchemaExpander(schema, dialect)
    expanded = expander.expand()
    patterns = expander.patterns

    def pattern(
        validator: Validator, expr: str, instance: object, _schema: Schema
    ) -> Iterator[ValidationError]:
        if isinstance(instance, str) and not patterns[expr].isinstance_python(instance):
            yield ValidationError("Pattern mismatch")

    # 'format' is annotation-only. All reference nodes are gone before
    # jsonschema ever sees the schema, including in nested alternatives.
    cls = (
        _extend(Draft202012Validator, {"pattern": pattern})
        if patterns
        else Draft202012Validator
    )
    return LocalValidator(cls(expanded))


def _number(value: str) -> float:
    v = float(value)
    if not math.isfinite(v):
        raise ValueError
    return v


def document(content: object) -> JsonValue:
    if not isinstance(content, str):
        raise TypeError
    if len(content) > MAX_OUTPUT or len(content.encode()) > MAX_OUTPUT:
        raise ValidationLimit
    value: JsonValue = json.loads(
        content,
        parse_constant=_number,
        parse_float=_number,
        object_pairs_hook=unique_object,
    )
    if _literal_size(value) > MAX_OUTPUT:
        raise ValidationLimit
    return value


def validate(content: object, schema: object) -> bool | None:
    try:
        validator = compile_schema(schema) if schema is not None else None
    except (ValueError, TypeError, RecursionError, ArithmeticError):
        return None
    try:
        value = document(content)
        if validator is None:
            return isinstance(value, dict)
        return validator.is_valid(value)
    except ValidationLimit:
        return None
    except (ValueError, TypeError, RecursionError, ArithmeticError):
        return False
