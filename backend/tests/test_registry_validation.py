"""Exercise the operator manifest boundary and account-specific capabilities."""

import json
import shutil
from copy import deepcopy
from datetime import date, timedelta

import pytest
from config.settings import FeaturePolicy
from model_registry import store, workflows
from model_registry.resolve import Contract
from model_registry.schema import Facts, Offering
from model_registry.sources import read_catalog, read_yaml
from storage.database import Workspace
from test_model_registry import ROOT

FACTS = {
    "name": "Example",
    "description": "A conversational model",
    "operation": "chat",
    "protocols": ["chat"],
    "inputs": ["text"],
    "outputs": ["text"],
}
SOURCE = "https://example.org/models"
REVIEWED = "2025-01-01"
ENTRY = {"model": "example/text", **FACTS}


@pytest.fixture
def catalog(tmp_path):
    shutil.copy(ROOT / "providers.yaml", tmp_path)
    (tmp_path / "models").mkdir()
    return tmp_path


def manifest(catalog, name="test.yaml", **fields):
    data = {
        "schema": 1,
        "provider": "openai",
        "reviewed": REVIEWED,
        "source": SOURCE,
        "models": [ENTRY],
        **fields,
    }
    (catalog / "models" / name).write_text(json.dumps(data))


@pytest.mark.parametrize(
    "fields,reason",
    [
        ({"provider": "missing"}, "Unknown or private provider"),
        ({"reviewed": "2025-02-30"}, "Invalid catalog review date"),
        (
            {"reviewed": (date.today() + timedelta(days=7)).isoformat()},
            "Future catalog review date",
        ),
        ({"defaults": {"unknown": True}}, "Unknown defaults"),
        ({"models": [{}]}, "requires exactly one"),
        ({"models": [{"model": "invalid"}]}, "Specify a creator/model"),
        (
            {"models": [{"extends": "example/m", "omit": ["token"]}]},
            "Unknown omitted field",
        ),
        ({"models": [{"extends": "example/m"}]}, "Unknown model reference"),
        ({"models": [ENTRY, ENTRY]}, "Conflicting model definition"),
        (
            {"models": [ENTRY, {"extends": "example/text", "protocols": ["chat"]}]},
            "Duplicate provider offering",
        ),
    ],
)
def test_rejects_invalid_or_ambiguous_model_sources(catalog, fields, reason):
    manifest(catalog, **fields)
    with pytest.raises(ValueError, match=reason):
        read_catalog(catalog)


def test_provider_and_file_requirements(catalog):
    with pytest.raises(ValueError, match="Invalid number of model manifests"):
        read_catalog(catalog)
    config = catalog / "providers.yaml"
    # Do not mutate the cached source while creating an invalid fixture.
    doc = deepcopy(read_yaml(config))
    del doc["providers"]["openai"]
    config.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="Every built-in adapter"):
        read_catalog(catalog)
    link = catalog / "link.yaml"
    link.symlink_to(config)
    with pytest.raises(ValueError, match="Invalid catalog file"):
        read_yaml(link)


def test_catalog_bounds_combined_offerings_before_resolving_references(catalog):
    references = [{"extends": "example/text"}] * 2000
    for index in range(10):
        manifest(catalog, f"{index}.yaml", models=references)
    manifest(catalog)
    with pytest.raises(ValueError, match="Too many provider offerings"):
        read_catalog(catalog)


@pytest.mark.parametrize(
    "invalid,reason",
    [
        ({"description": "invalid\x00value"}, "Invalid model text"),
        ({"inputs": ["unknown"]}, "Unknown input modality"),
        ({"outputs": ["unknown"]}, "Unknown output modality"),
        ({"max_images": 2}, "Image limit requires image input"),
        ({"durations": [2]}, "Duration requires video or audio"),
        ({"ratios": ["1:1"]}, "Aspect ratios require"),
        ({"reasoning": False, "efforts": ["low"]}, "Reasoning efforts"),
        ({"dimensions": 32}, "Vector dimensions"),
        ({"operation": "transcription"}, "Transcription requires audio"),
        (
            {"prices": [{"starts": "", "direction": "input", "usd": 1}]},
            "Use an ISO date",
        ),
    ],
)
def test_capability_limits_are_valid_only_for_matching_operations(invalid, reason):
    payload = FACTS | invalid
    with pytest.raises(ValueError, match=reason):
        Facts.model_validate(payload)


def test_listing_hints_preserve_false_flags_and_only_unconditional_api_rates():
    facts = Facts.model_validate(
        FACTS
        | {
            "structured": False,
            "reasoning": True,
            "outputs": ["text", "audio"],
            "inputs": ["text", "image"],
            "context": 4096,
            "output_limit": 512,
            "prices": [
                {"direction": "input", "usd": 2},
                {"direction": "output", "usd": 3, "tier": "premium"},
                {"direction": "cache_read", "usd": 0.1, "variable": True},
            ],
        }
    )
    item = Offering(
        provider="openai",
        channel="api",
        upstream_id="text",
        canonical_id="example/text",
        facts=facts,
        reviewed=REVIEWED,
        source=SOURCE,
    )
    hints = store.hints(item)
    assert hints["input_usd"] == 2
    assert "output_usd" not in hints
    assert "cache_read_usd" not in hints
    assert hints["context"] == 4096
    assert hints["output"] == 512
    assert hints["structured_outputs"] is False
    assert hints["reasoning"] is True
    assert hints["input_image"] is True
    assert hints["output_audio"] is True
    assert hints["input_video"] is False
    subscription = item.model_copy(update={"channel": "subscription"})
    assert "input_usd" not in store.hints(subscription)


def test_unusable_image_route_and_incomplete_modes_are_not_grants():
    row = Workspace(id="local", config={"accounts": {}, "providers": {"cloud": {}}})
    link = Contract("rev", "openai", "m", "listing", "image", True)
    info = {
        "output_image": True,
        "image_profile": {
            "image_backend": None,
            "image_sizes": [],
            "image_qualities": [],
            "image_min_inputs": 2,
            "image_max_inputs": 4,
            "image_editing": True,
            "image_references": True,
            "image_mask": True,
        },
        **{
            "input_" + key: key == "image"
            for key in ("text", "image", "audio", "video", "file")
        },
    }
    limited = FeaturePolicy.model_validate({"defaults": {"image_references": False}})
    view = workflows.private_access(row, link, "cloud", "m", 120, info, limited)
    assert view.inputs == ["image"]
    assert view.outputs is None
    assert not view.enabled
    assert view.image is None
    assert view.operations == []
    granted = workflows.private_access(
        row, link, "cloud", "m", 120, info, FeaturePolicy()
    )
    assert granted.operations == ["image"]
    assert granted.image.image_max_inputs == 4
