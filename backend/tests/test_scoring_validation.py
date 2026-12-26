"""Validate batch sizes and provider envelopes before returning scoring results."""

import base64
import json
import struct
from types import SimpleNamespace

import httpx
import pytest
from media import content_files
from protocols import embeddings, moderation, rerank, scoring

VECTOR = {"index": 0, "object": "embedding", "embedding": [0.25]}
USAGE = {"prompt_tokens": 1, "total_tokens": 1}
ENVELOPE = {"object": "list", "data": [VECTOR], "usage": USAGE}
MODERATION = {"categories": {"label": False}, "category_scores": {"label": 0.1}}


@pytest.mark.parametrize("overrides", [{"model": ""}, {"user": "unprintable\n"}])
def test_embedding_identifiers_must_be_safe_text(overrides):
    raw = json.dumps({"model": "model", "input": "text", **overrides})
    with pytest.raises(ValueError):
        embeddings.parse(raw)


def test_embedding_token_cap_applies_to_the_combined_batch():
    inputs = [[1] * 7500] * 40
    raw = json.dumps({"model": "m", "input": inputs})
    _, view = embeddings.parse(raw)
    assert view["_embedding"].token_ids
    assert view["_embedding"].total == 300000
    over = json.dumps({"model": "m", "input": [*inputs, [1]]})
    with pytest.raises(ValueError):
        embeddings.parse(over)


@pytest.mark.parametrize(
    "value",
    [{}, "ñ", "", "AA==", base64.b64encode(struct.pack("<f", float("inf"))).decode()],
)
def test_base64_vectors_must_contain_complete_finite_floats(value):
    body = {**ENVELOPE, "data": [{**VECTOR, "embedding": value}]}
    with pytest.raises(ValueError):
        embeddings.validate(body, {"input": "hi", "encoding_format": "base64"}, "m")


@pytest.mark.parametrize(
    "body",
    [
        {**ENVELOPE, "error": {"message": "private"}},
        {**ENVELOPE, "data": []},
        {**ENVELOPE, "data": [None]},
        {**ENVELOPE, "usage": {"prompt_tokens": 1, "total_tokens": 2}},
    ],
)
def test_embedding_envelopes_require_a_matching_row_and_consistent_usage(body):
    with pytest.raises(ValueError):
        embeddings.validate(body, {"input": "hi"}, "m")


@pytest.mark.parametrize(
    ("mime", "payload"),
    [("text/html", {}), ("application/json", {"error": {"message": "private"}})],
)
async def test_invalid_embedding_and_scoring_envelopes_stop_before_conversion(
    mime, payload
):
    call = SimpleNamespace(meter=None, embedding=True)
    response = httpx.Response(200, json=payload)
    with pytest.raises(ValueError):
        await embeddings.receive(response, mime, {}, call)
    with pytest.raises(ValueError):
        await scoring.receive(response, mime, {}, call, rerank.normalize)


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ({"model": "m", "input": [42]}, content_files.FileProblem),
        ({"input": "hello"}, content_files.FileProblem),
        ({"model": " ", "input": "hello"}, ValueError),
    ],
)
def test_moderation_requires_a_model_and_valid_items(body, problem):
    raw = json.dumps(body)
    with pytest.raises(problem):
        moderation.parse(raw)


def test_moderation_requires_a_label_map():
    with pytest.raises(TypeError):
        moderation.result(None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"category_scores": {"other": 0.2}},
        {"category_scores": {"label": 1.01}},
        {"category_scores": {"label": True}},
        {"flagged": 1},
        {"category_applied_input_types": {"label": ["video"]}},
        {"category_applied_input_types": {"other": ["image"]}},
    ],
)
def test_moderation_rejects_conflicting_or_out_of_range_scores(overrides):
    with pytest.raises(ValueError):
        moderation.result({**MODERATION, **overrides})


def test_rerank_limits_wire_size_before_deserializing_and_rejects_unstructured_rows():
    oversized = b" " * (content_files.TEXT_LIMIT + 1)
    with pytest.raises(OverflowError):
        rerank.parse(oversized)
    with pytest.raises(TypeError):
        rerank.normalize({"results": [None]}, {"documents": ["one"], "top_n": 1}, None)
