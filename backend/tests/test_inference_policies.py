"""Alias permissions and output checks must fail closed on mismatched input."""

import json

import pytest
from config.settings import Check
from fastapi import HTTPException
from inference import policies
from test_routing import config


@pytest.mark.parametrize(
    "settings, data, engine, status, code",
    [
        (
            {"search_provider": "provider"},
            {"web_search_options": {}},
            "searxng",
            403,
            "search_provider_disabled",
        ),
        (
            {"allow_reasoning": False},
            {"reasoning_effort": "high"},
            None,
            403,
            "reasoning_effort_disabled",
        ),
        (
            {"output_schema": {"type": "integer"}, "send_schema": True},
            {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "out", "schema": {"type": "string"}},
                }
            },
            None,
            400,
            "alias_schema_conflict",
        ),
    ],
)
def test_client_settings_cannot_override_alias_restrictions(
    settings, data, engine, status, code
):
    cfg = config(**settings)
    with pytest.raises(HTTPException) as issue:
        policies.apply(
            cfg.aliases["test"], data, cfg.projects["app"], search_provider=engine
        )
    assert issue.value.status_code == status
    assert issue.value.detail == code


def test_field_checks_preserve_json_pointer_escapes_types_and_evidence():
    checks = [
        Check(path="/rows/0/a~1b/~0", operator="exists"),
        Check(path="/rows/0/value", operator="equals", value=1),
        Check(path="/keys", operator="contains", value="one"),
        Check(path="/rows/0/value", operator="equals_field", source="/total"),
        Check(path="/keys", operator="subset_of", source="/allowed"),
    ]
    output = {
        "rows": [{"a/b": {"~": None}, "value": 1}],
        "keys": ["two", "one"],
        "total": 1,
    }
    evidence = [
        {"role": "user", "content": json.dumps({"allowed": ["one", "two", "three"]})}
    ]
    assert policies.check_fields(json.dumps(output), checks, evidence)
    for change in [
        {"rows": []},
        {"rows": [None]},
        {"total": True},
        {"keys": ["one", "unavailable"]},
        {"keys": ["two"]},
        {"keys": "one"},
    ]:
        assert not policies.check_fields(
            json.dumps({**output, **change}), checks, evidence
        )
    assert not policies.check_fields(json.dumps(output), checks, [])


@pytest.mark.parametrize("path", ["/ids/01", "/ids/-1", "/ids/2", "/ids/0/value"])
def test_noncanonical_index_or_missing_field_is_a_check_failure(path):
    assert not policies.check_fields(
        '{"ids":[1,2]}', [Check(path=path, operator="exists")], []
    )


def test_subset_requires_two_arrays_even_for_matching_values():
    check = Check(path="", operator="subset_of", source="")
    assert not policies.check_fields(
        '"same"', [check], [{"role": "user", "content": '"same"'}]
    )


def test_field_reference_without_a_source_cannot_authorize_output():
    check = Check(path="/approved", operator="equals_field", source="/flag")
    stale = check.model_copy(update={"source": None})
    assert not policies.check_fields('{"approved":true,"flag":true}', [stale], [])
