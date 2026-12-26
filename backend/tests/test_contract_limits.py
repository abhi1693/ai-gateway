"""Limit schema expansion and response validation before processing user content."""

import pytest
from jsonschema import Draft202012Validator
from protocols import contracts


@pytest.mark.parametrize(
    "schema,keyword,reason",
    [
        (False, "schema", "invalid_schema"),
        ({"const": float("inf")}, "schema", "invalid_schema"),
        ({"items": True}, "schema", "invalid_schema"),
        ({"$defs": []}, "$defs", "invalid_schema"),
        ({"properties": []}, "properties", "invalid_schema"),
        ({"additionalProperties": {}}, "additionalProperties", "unsupported_keyword"),
    ],
)
def test_unsupported_schema_fails_without_echoing_the_value(schema, keyword, reason):
    with pytest.raises(contracts.Issue) as problem:
        contracts.compile_schema(schema)
    assert problem.value.detail["keyword"] == keyword
    assert problem.value.detail["code"] == reason


def test_boolean_validator_cannot_bypass_the_supported_schema_subset():
    validator = contracts.LocalValidator(Draft202012Validator(True))
    with pytest.raises(contracts.Issue, match="invalid_schema"):
        validator.is_valid({"private": "not reflected"})


def test_pattern_budget_counts_only_distinct_patterns():
    props = {f"field{i}": {"pattern": f"^text{i}$"} for i in range(16)}
    props["copy"] = {"pattern": "^text0$"}
    schema = {"properties": props}
    assert contracts.compile_schema(schema).is_valid({"copy": "text0"})
    props["extra"] = {"pattern": "^new$"}
    with pytest.raises(contracts.Issue) as problem:
        contracts.compile_schema(schema)
    assert problem.value.detail["code"] == "schema_too_complex"
    assert problem.value.detail["pointer"] == "/properties/extra/pattern"


def test_array_work_budget_includes_the_container():
    validator = contracts.compile_schema({"items": {}})
    values = [None] * contracts.MAX_WORK
    with pytest.raises(contracts.ValidationLimit):
        validator.is_valid(values)


def test_document_must_be_text_and_fit_after_numeric_expansion():
    with pytest.raises(TypeError):
        contracts.document(b"{}")
    # 1e16 serializes as 1e+16. Limit the expanded value as well as the wire bytes.
    compact = "[" + ",".join(["1e16"] * 12000) + "]"
    assert len(compact) <= contracts.MAX_OUTPUT
    with pytest.raises(contracts.ValidationLimit):
        contracts.document(compact)
